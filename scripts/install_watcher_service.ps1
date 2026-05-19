# install_watcher_service.ps1 — register the Telegram reply_watcher to run
# whenever you log in.
#
# Uses Windows Task Scheduler (USER-LEVEL, no admin required). Originally
# planned as a Windows service via NSSM, but Windows requires admin to install
# AND start services. Task Scheduler at user level needs neither.
#
# The task:
#   - triggers when YOU log into Windows
#   - restarts every 5 minutes if the watcher crashes (unlimited retries)
#   - "If running, do not start another instance" prevents duplicates
#   - runs forever (no ExecutionTimeLimit)
#   - logs to data\logs\watcher.{out,err}.log
#
# Tradeoff vs a real service: watcher doesn't run when you're logged out. That's
# fine — nobody's tapping Telegram buttons when you're not at the machine, and
# the watcher catches up on pending updates when it next starts (Telegram queues
# the last 24h of updates).
#
# Re-run any time you change the watcher code — script is idempotent.

$ErrorActionPreference = "Stop"

$taskName    = "workflowAI-reply-watcher"
$projectRoot = Split-Path -Parent $PSScriptRoot
$logsDir     = Join-Path $projectRoot "data\logs"

# ─── 1. Resolve the project venv's python.exe ─────────────────────────────
$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Project venv python not found at: $venvPython" -ForegroundColor Red
    Write-Host "Run 'uv sync --all-extras' from the project root first."
    exit 1
}
Write-Host "Using venv python: $venvPython"

# Pythonw.exe (no console window) is preferred when available, so the watcher
# runs as a background process without flashing a black window at login.
$venvPythonw = Join-Path $projectRoot ".venv\Scripts\pythonw.exe"
$exeToUse = if (Test-Path $venvPythonw) { $venvPythonw } else { $venvPython }
Write-Host "Will launch:        $exeToUse"

# ─── 2. Ensure logs dir exists ────────────────────────────────────────────
New-Item -ItemType Directory -Force -Path $logsDir | Out-Null

# ─── 3. Idempotent: remove existing task with same name ───────────────────
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Write-Host "Existing task detected. Removing it first..."
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "  removed."
}

# ─── 4. Build the action ──────────────────────────────────────────────────
# We launch via cmd.exe so we can redirect stdout/stderr to log files. Python
# itself doesn't take a redirect flag — only the shell does.
$outLog = Join-Path $logsDir "watcher.out.log"
$errLog = Join-Path $logsDir "watcher.err.log"
# Use a wrapper that timestamps each line and redirects output.
$cmdArgs = "/c `"`"$exeToUse`" -m workflowai.notifications.reply_watcher >> `"$outLog`" 2>> `"$errLog`"`""
$action = New-ScheduledTaskAction `
    -Execute "cmd.exe" `
    -Argument $cmdArgs `
    -WorkingDirectory $projectRoot

# ─── 5. Triggers: at logon (for the current user) ─────────────────────────
$trigger = New-ScheduledTaskTrigger -AtLogOn -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)

# ─── 6. Settings: restart-on-failure, run-forever, single-instance ────────
# RestartCount=999 is the max Task Scheduler allows in PowerShell.
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartInterval (New-TimeSpan -Minutes 5) `
    -RestartCount 999 `
    -ExecutionTimeLimit ([TimeSpan]::Zero)   # 0 = run forever

# ─── 7. Register ──────────────────────────────────────────────────────────
Write-Host ""
Write-Host "Registering scheduled task '$taskName'..."
Register-ScheduledTask `
    -TaskName $taskName `
    -Description "Long-polls Telegram getUpdates and routes inline-button taps + freeform replies into the workflowAI app DB. Part of the workflowAI autonomous job-application system." `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -RunLevel Limited | Out-Null
Write-Host "  registered."

# ─── 8. Start it now so the watcher is alive without requiring a logout/login ─
Write-Host ""
Write-Host "Starting the task right now..."
Start-ScheduledTask -TaskName $taskName

# Give it a couple seconds to spin up
Start-Sleep -Seconds 3
$info = Get-ScheduledTaskInfo -TaskName $taskName
$task = Get-ScheduledTask -TaskName $taskName

Write-Host ""
Write-Host "Task state: $($task.State)"
Write-Host "Last run:   $($info.LastRunTime)  (result code: $($info.LastTaskResult))"
Write-Host ""
Write-Host "Logs:"
Write-Host "  stdout: $outLog"
Write-Host "  stderr: $errLog"
Write-Host ""
Write-Host "Manual control:"
Write-Host "  Get-ScheduledTask -TaskName $taskName | Format-List"
Write-Host "  Start-ScheduledTask  -TaskName $taskName"
Write-Host "  Stop-ScheduledTask   -TaskName $taskName"
Write-Host "  Unregister-ScheduledTask -TaskName $taskName -Confirm:`$false"
Write-Host ""
Write-Host "The task will auto-start every time you log into Windows from now on."
