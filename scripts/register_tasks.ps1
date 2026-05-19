# register_tasks.ps1 — register every workflowAI background task with Windows
# Task Scheduler. Idempotent: re-running deletes-then-recreates each entry.
#
# Tasks created (all run as the current user, no admin needed):
#   workflowAI-discover          08:00 + 18:00 daily   discover_cmd
#   workflowAI-score             08:15 + 18:15 daily   score_cmd --limit 200
#   workflowAI-linkedin-discover 09:00 daily            linkedin_discover_cmd (browser)
#   workflowAI-apply             11:00 daily            apply_cmd (capped by max_apps_per_day)
#   workflowAI-responses         06:30 + 12:30 + 18:30  responses_cmd (Gmail polling)
#   workflowAI-digest            21:00 daily            digest_cmd
#   workflowAI-smoketest         23:30 daily            smoketest.ps1
#
# Catch-up on missed runs: each task has -StartWhenAvailable, so if your machine
# was off at the scheduled time, the task fires shortly after the next boot.
# (Daily tasks fire only ONCE on catch-up regardless of how many days were missed.)
#
# Reply watcher is intentionally NOT scheduled — it's a long-running service
# installed separately via `scripts\install_watcher_service.ps1` (NSSM).
#
# Run from a normal PowerShell (user-level task) — admin not required.

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$uvExe = (Get-Command uv -ErrorAction Stop).Source
$pwshExe = (Get-Command powershell -ErrorAction Stop).Source

# Wrapper that cd's to project root, runs uv command, captures exit code.
function New-PythonAction([string]$module, [string[]]$extraArgs = @()) {
    $argString = ($extraArgs | ForEach-Object { '"' + $_ + '"' }) -join ' '
    return New-ScheduledTaskAction `
        -Execute $uvExe `
        -Argument "run python -m $module $argString" `
        -WorkingDirectory $projectRoot
}

function New-PowerShellAction([string]$scriptPath) {
    return New-ScheduledTaskAction `
        -Execute $pwshExe `
        -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`"" `
        -WorkingDirectory $projectRoot
}

function Register-WA-Task {
    param(
        [string]$Name,
        $Action,
        $Trigger,
        [string]$Description = ""
    )
    # Idempotent: delete existing task with same name
    if (Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
        Write-Host "  deleted existing $Name"
    }
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -ExecutionTimeLimit ([TimeSpan]::FromHours(2))
    Register-ScheduledTask `
        -TaskName $Name `
        -Description $Description `
        -Action $Action `
        -Trigger $Trigger `
        -Settings $settings `
        -RunLevel Limited | Out-Null
    Write-Host "  registered $Name"
}

# All times below are LOCAL system time. The user's machine is set to IST (UTC+5:30);
# adjust if you're in a different zone.

Write-Host "Registering workflowAI scheduled tasks..."
Write-Host ""

# Reduced schedule (user requested quality > quantity, 5 apps/day cap):
#   discover : 2x/day  (08:00 + 18:00)
#   score    : 2x/day  (08:15 + 18:15) — 15 min after discover so scoring sees fresh jobs
#   apply    : 1x/day  (11:00) — after morning scoring has had ~2.5 hrs to finish
#   digest   : 1x/day  (21:00) — Telegram summary + cost-alert tripwire
#   smoketest: 1x/day  (23:30) — health check, pings Telegram on failure
#
# All tasks use -StartWhenAvailable: if your machine was off at the scheduled
# time, the task fires on next boot. Daily tasks only fire ONCE on catch-up
# (no flood of N missed runs); repetition-pattern tasks resume on next interval.

# 1. discover_cmd  -- 08:00 + 18:00 daily
$discoverTriggers = @(
    (New-ScheduledTaskTrigger -Daily -At "08:00"),
    (New-ScheduledTaskTrigger -Daily -At "18:00")
)
Register-WA-Task `
    -Name "workflowAI-discover" `
    -Action (New-PythonAction "workflowai.pipelines.discover_cmd") `
    -Trigger $discoverTriggers `
    -Description "Discover new jobs from ATS APIs and boards. Runs at 08:00 + 18:00."

# 2. score_cmd  -- 08:15 + 18:15 daily (offset from discover so it sees fresh inserts)
$scoreTriggers = @(
    (New-ScheduledTaskTrigger -Daily -At "08:15"),
    (New-ScheduledTaskTrigger -Daily -At "18:15")
)
Register-WA-Task `
    -Name "workflowAI-score" `
    -Action (New-PythonAction "workflowai.pipelines.score_cmd" @("--limit", "200")) `
    -Trigger $scoreTriggers `
    -Description "Score new jobs via gpt-4o (throttled 20s/call). Runs at 08:15 + 18:15."

# 3. linkedin_discover  -- once daily at 09:00 (between morning discover/score and apply).
#    Browser-driven LinkedIn job search in the user's logged-in Chrome profile.
#    Hard-capped at 3 search queries + 50 jobs per day in the discovery code itself.
$linkedinTrigger = New-ScheduledTaskTrigger -Daily -At "09:00"
Register-WA-Task `
    -Name "workflowAI-linkedin-discover" `
    -Action (New-PythonAction "workflowai.pipelines.linkedin_discover_cmd") `
    -Trigger $linkedinTrigger `
    -Description "Browser-driven LinkedIn job search (main account, rate-capped). Headed Chrome only."

# 4. apply_cmd  -- once daily at 11:00; respects max_apps_per_day from profile.yaml
$applyTrigger = New-ScheduledTaskTrigger -Daily -At "11:00"
Register-WA-Task `
    -Name "workflowAI-apply" `
    -Action (New-PythonAction "workflowai.pipelines.apply_cmd") `
    -Trigger $applyTrigger `
    -Description "Run dry-run applications on top-scored jobs. Caps at max_apps_per_day from profile.yaml (default 5)."

# 5. responses_cmd  -- 3x daily (06:30 / 12:30 / 18:30). Polls Gmail for recruiter
#    responses, classifies new ones via gpt-4o-mini, pings Telegram on interview/offer.
$responsesTriggers = @(
    (New-ScheduledTaskTrigger -Daily -At "06:30"),
    (New-ScheduledTaskTrigger -Daily -At "12:30"),
    (New-ScheduledTaskTrigger -Daily -At "18:30")
)
Register-WA-Task `
    -Name "workflowAI-responses" `
    -Action (New-PythonAction "workflowai.pipelines.responses_cmd") `
    -Trigger $responsesTriggers `
    -Description "Scan Gmail for recruiter replies; classify + alert on interview/offer."

# 4. digest_cmd daily at 21:00
$digestTrigger = New-ScheduledTaskTrigger -Daily -At "21:00"
Register-WA-Task `
    -Name "workflowAI-digest" `
    -Action (New-PythonAction "workflowai.pipelines.digest_cmd") `
    -Trigger $digestTrigger `
    -Description "Send daily Telegram summary + check cost-alert thresholds."

# 5. smoketest daily at 23:30
$smoketestTrigger = New-ScheduledTaskTrigger -Daily -At "23:30"
Register-WA-Task `
    -Name "workflowAI-smoketest" `
    -Action (New-PowerShellAction (Join-Path $PSScriptRoot "smoketest.ps1")) `
    -Trigger $smoketestTrigger `
    -Description "Nightly health check; pings Telegram on failure."

Write-Host ""
Write-Host "Done. Inspect via Task Scheduler GUI or:"
Write-Host "  Get-ScheduledTask -TaskName workflowAI-*"
Write-Host ""
Write-Host "Unregister all with: scripts\unregister_tasks.ps1"
