# smoketest.ps1 — nightly health check. Pings Telegram on failure.
# Run via Task Scheduler at e.g. 23:00 IST. If any check below fails, the script
# exits non-zero and Telegram gets a "[Smoketest FAILED]" message with details.
#
# Checks:
#   1. data/workflow.db exists and is queryable
#   2. No application has been stuck in 'running' for >2 hours
#   3. Reply watcher process is running (best-effort: looks for a python process
#      with reply_watcher in its command line)
#   4. Yesterday's digest fired (entry exists in scores or applications for yesterday)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

$failures = @()

function Check-DBExists {
    $db = Join-Path $projectRoot "data\workflow.db"
    if (-not (Test-Path $db)) {
        $script:failures += "DB missing at $db"
        return
    }
    # Try a trivial query
    try {
        $output = & uv run python -c "import sqlite3; c=sqlite3.connect(r'$db'); print(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0])" 2>&1
        if ($LASTEXITCODE -ne 0) {
            $script:failures += "DB query failed: $output"
        }
    } catch {
        $script:failures += "DB query exception: $_"
    }
}

function Check-StuckApplications {
    $sql = "SELECT COUNT(*) FROM applications WHERE status = 'running' AND started_at <= datetime('now', '-2 hours')"
    try {
        $count = & uv run python -c "import sqlite3; c=sqlite3.connect(r'$(Join-Path $projectRoot 'data\workflow.db')'); print(c.execute(`"$sql`").fetchone()[0])" 2>&1
        if ([int]$count -gt 0) {
            $script:failures += "$count applications stuck in 'running' for >2h"
        }
    } catch {
        $script:failures += "Stuck-apps check failed: $_"
    }
}

function Check-ReplyWatcherRunning {
    # Best-effort: look for python.exe processes with reply_watcher in CommandLine
    try {
        $procs = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction Stop |
                 Where-Object { $_.CommandLine -like '*reply_watcher*' }
        if (-not $procs) {
            $script:failures += "Reply watcher process not detected (no python.exe with reply_watcher in cmdline)"
        }
    } catch {
        # CIM permissions can fail in user-level Task Scheduler context — just warn, don't fail
        Write-Host "WARN: reply_watcher process check skipped: $_"
    }
}

function Check-RecentActivity {
    # In a healthy system, jobs OR scores OR applications should have *something*
    # in the last 24h. If all three are stale, something's wrong.
    $sql = "SELECT (SELECT COUNT(*) FROM jobs WHERE discovered_at >= datetime('now','-24 hours')) + (SELECT COUNT(*) FROM scores WHERE scored_at >= datetime('now','-24 hours')) + (SELECT COUNT(*) FROM applications WHERE started_at >= datetime('now','-24 hours'))"
    try {
        $count = & uv run python -c "import sqlite3; c=sqlite3.connect(r'$(Join-Path $projectRoot 'data\workflow.db')'); print(c.execute(`"$sql`").fetchone()[0])" 2>&1
        if ([int]$count -eq 0) {
            $script:failures += "No discovery/scoring/applying activity in last 24h — Task Scheduler may be broken"
        }
    } catch {
        $script:failures += "Activity check failed: $_"
    }
}

# Run all checks
Check-DBExists
Check-StuckApplications
Check-ReplyWatcherRunning
Check-RecentActivity

if ($failures.Count -gt 0) {
    Write-Host "SMOKETEST FAILED:" -ForegroundColor Red
    $failures | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
    # Ping Telegram via the bot. Plain text, no fancy formatting.
    $msg = "[Smoketest FAILED] " + ($failures -join "; ")
    # Truncate to Telegram message limit (4096)
    if ($msg.Length -gt 4000) { $msg = $msg.Substring(0, 4000) + "..." }
    try {
        $msg = $msg.Replace("`"", "")  # strip quotes for safe interpolation
        & uv run python -c "import asyncio; from workflowai.notifications.telegram_bot import get_bot; asyncio.run(get_bot().send_text('$msg'))" 2>&1 | Out-Null
    } catch {
        Write-Host "WARN: failed to ping Telegram: $_"
    }
    exit 1
} else {
    Write-Host "SMOKETEST OK"
    exit 0
}
