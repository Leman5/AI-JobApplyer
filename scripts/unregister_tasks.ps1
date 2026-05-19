# unregister_tasks.ps1 — cleanly remove every workflowAI-* task from Task Scheduler.

$ErrorActionPreference = "Stop"
$tasks = Get-ScheduledTask -TaskName "workflowAI-*" -ErrorAction SilentlyContinue
if (-not $tasks) {
    Write-Host "No workflowAI-* tasks found."
    exit 0
}

foreach ($t in $tasks) {
    Write-Host "Removing $($t.TaskName)..."
    Unregister-ScheduledTask -TaskName $t.TaskName -Confirm:$false
}
Write-Host "Done. Removed $($tasks.Count) tasks."
