# Report whether the archive is still growing, to a dead-man's-switch service.
#
#   .\scripts\watchdog.ps1 -PingUrl https://hc-ping.com/<uuid>
#
# Registered as a scheduled task by install_watchdog_task.ps1. Run it by hand
# first to check it works.
#
# WHY A DEAD-MAN'S SWITCH RATHER THAN A DASHBOARD
# Both times this capture stopped, nothing looked wrong. The process was alive,
# the log had no errors, the file count was climbing whenever anyone looked.
# What was needed was not an easier way to check, but being told without
# checking. So the healthy path pings and the unhealthy path does not, which
# means the alert fires for causes this script never anticipated -- the machine
# sleeping, the battery dying, Windows rebooting, wifi dropping, the disk
# filling -- including the ones that stop this script from running at all.
#
# Three signals, deliberately:
#   * ping /start  -- nothing, it is just a run marker
#   * ping <url>   -- checked, and the archive is genuinely still growing
#   * ping /fail   -- checked, and it is NOT. Alerts immediately rather than
#                     waiting out the grace period.
# Silence is the fourth, and the one that matters most: it covers everything
# that stops the check itself.
#
# Same style constraints as the other .ps1 here: no here-strings, no Add-Type,
# no P/Invoke, stored CRLF.

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$PingUrl,
    [int]$TimeoutSec = 20
)

$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$venvPy = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "no venv at $venvPy -- run scripts\bootstrap_host.ps1 first"
    exit 1
}

# Old machines often still default to TLS 1.0/1.1, which every ping service
# refuses. Without this the watchdog fails silently and looks like an outage.
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
} catch {
    Write-Host "could not set TLS 1.2; ping may fail on this Windows build"
}

function Send-Ping([string]$suffix, [string]$body) {
    $url = $PingUrl.TrimEnd("/") + $suffix
    try {
        # -UseBasicParsing: the IE engine is absent on fresh installs and
        # Invoke-WebRequest hangs waiting for first-run configuration without it.
        if ($body) {
            Invoke-WebRequest -Uri $url -Method Post -Body $body `
                -TimeoutSec $TimeoutSec -UseBasicParsing | Out-Null
        } else {
            Invoke-WebRequest -Uri $url -TimeoutSec $TimeoutSec -UseBasicParsing | Out-Null
        }
        return $true
    } catch {
        Write-Host "ping to $url failed: $($_.Exception.Message)"
        return $false
    }
}

Send-Ping "/start" $null | Out-Null

# --quiet reads filename timestamps only, so this stays fast and does not
# contend with the archiver for the files it is writing.
$report = & $venvPy -m scripts.check_capture --quiet 2>&1 | Out-String
$healthy = ($LASTEXITCODE -eq 0)

Write-Host $report

if ($healthy) {
    # Body is posted so the service's log shows the uptime and peak coverage at
    # each check, not just that something was alive.
    if (Send-Ping "" $report) { Write-Host "pinged healthy" }
} else {
    if (Send-Ping "/fail" $report) { Write-Host "pinged FAIL" }
}

# Exit code mirrors capture health, so Task Scheduler's Last Run Result is
# also readable at a glance on the machine itself.
if ($healthy) { exit 0 } else { exit 1 }
