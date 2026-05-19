# uninstall_watcher_service.ps1 — stop and remove the reply-watcher scheduled task.
#
# Doesn't touch any data or config — pure scheduler cleanup. No admin required.

$ErrorActionPreference = "Stop"
$taskName = "workflowAI-reply-watcher"

$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Host "Task '$taskName' not found. Nothing to do."
} else {
    Write-Host "Stopping $taskName..."
    try { Stop-ScheduledTask -TaskName $taskName -ErrorAction Stop } catch { }
    Write-Host "Removing $taskName..."
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "Removed."
}

# Also clean up the abandoned NSSM service if one is lingering from an earlier
# attempt. We can detect it but not remove it (requires admin). Surface the fact.
$nssmService = Get-Service -Name $taskName -ErrorAction SilentlyContinue
if ($nssmService) {
    Write-Host ""
    Write-Host "Note: an NSSM-installed service with the same name is still registered." -ForegroundColor Yellow
    Write-Host "  Status: $($nssmService.Status)"
    Write-Host "  Removing it requires admin. Either:"
    Write-Host "    - leave it (it's stopped and won't start without admin)"
    Write-Host "    - or get an admin to run: sc.exe delete $taskName"
}
