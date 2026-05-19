# install_chrome_profile.ps1 — one-time helper to seed the persistent Chrome
# profile used by the apply runner. Run this once after Phase 4 ships.
#
# What it does:
#   1. Confirms Chrome is installed.
#   2. Launches Chrome pointed at data\chrome-profile (the same dir the agent uses).
#   3. You log into LinkedIn, Seek, and any company portals you'd want pre-authenticated.
#   4. Close the window when done. The session cookies persist for future runs.
#
# Re-run any time a site asks you to log in again.

$ErrorActionPreference = "Stop"

# Find Chrome.exe — covers both per-user and system-wide installs
$chromeCandidates = @(
    "C:\Program Files\Google\Chrome\Application\chrome.exe",
    "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "$env:LocalAppData\Google\Chrome\Application\chrome.exe"
)

$chromeExe = $null
foreach ($candidate in $chromeCandidates) {
    if (Test-Path $candidate) {
        $chromeExe = $candidate
        break
    }
}

if (-not $chromeExe) {
    Write-Error "Chrome not found in any standard location. Install Chrome and re-run."
    exit 1
}

# Resolve the project root and chrome-profile dir
$projectRoot = Split-Path -Parent $PSScriptRoot
$profileDir  = Join-Path $projectRoot "data\chrome-profile"

if (-not (Test-Path $profileDir)) {
    New-Item -ItemType Directory -Force -Path $profileDir | Out-Null
    Write-Host "Created profile dir at $profileDir"
}

Write-Host ""
Write-Host "==> Launching Chrome with the workflowAI profile"
Write-Host "    Profile dir: $profileDir"
Write-Host ""
Write-Host "    Next steps:"
Write-Host "      1. Log into LinkedIn  (https://www.linkedin.com/login)"
Write-Host "      2. Log into Seek      (https://www.seek.com.au) if you want AU job-board reads"
Write-Host "      3. Optionally log into Workday / SmartRecruiters / etc. for any company"
Write-Host "         whose career portal you want pre-authenticated."
Write-Host "      4. Close the Chrome window when done."
Write-Host ""
Write-Host "    Session cookies persist in the profile dir. Future runs reuse this login."
Write-Host ""

& $chromeExe `
    --user-data-dir="$profileDir" `
    --profile-directory="Default" `
    --no-first-run `
    --no-default-browser-check `
    "https://www.linkedin.com/login"

Write-Host ""
Write-Host "Chrome closed. Profile saved to $profileDir."
