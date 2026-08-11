# Register the capture watchdog to run every 10 minutes.
#
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_watchdog_task.ps1 -PingUrl https://hc-ping.com/<uuid>
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_watchdog_task.ps1 -Uninstall
#
# Must be run from an ELEVATED PowerShell (Run as administrator).
#
# The ping URL is a credential: anyone holding it can report this capture
# healthy. It is passed as a parameter and stored in the task definition, and it
# is deliberately never written to a file in the repo -- this repo is public.
#
# Same style constraints as the other .ps1 here: no here-strings, no Add-Type,
# no P/Invoke, stored CRLF.

[CmdletBinding()]
param(
    [string]$PingUrl,
    [string]$TaskName = "SeptaArchiverWatchdog",
    [int]$EveryMinutes = 10,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot

function Fail([string]$msg) {
    Write-Host ""
    Write-Host "STOPPED: $msg" -ForegroundColor Red
    exit 1
}

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host ""
    Write-Host "This needs an elevated PowerShell." -ForegroundColor Red
    Write-Host "Right-click Windows PowerShell, choose 'Run as administrator', then:"
    Write-Host "  cd $repo"
    Write-Host "  powershell -ExecutionPolicy Bypass -File .\scripts\install_watchdog_task.ps1 -PingUrl <url>"
    Fail "not running as administrator."
}

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed '$TaskName'. Alerts will stop; so will the checking." -ForegroundColor Green
    } else {
        Write-Host "No scheduled task named '$TaskName'."
    }
    exit 0
}

if (-not $PingUrl) { Fail "-PingUrl is required. Create a check at your ping service and paste its URL." }
if ($PingUrl -notmatch '^https://') { Fail "-PingUrl must be https." }

$script = Join-Path $repo "scripts\watchdog.ps1"
if (-not (Test-Path $script)) { Fail "$script not found. Is $repo the septa repo?" }
if (-not (Test-Path (Join-Path $repo ".venv\Scripts\python.exe"))) {
    Fail "no venv. Run scripts\bootstrap_host.ps1 first."
}

# Prove it works before scheduling it. A watchdog that was never run by hand is
# a watchdog you find out about at the moment you needed it.
Write-Host "Testing the watchdog once before scheduling it..." -ForegroundColor Cyan
& powershell -NoProfile -ExecutionPolicy Bypass -File $script -PingUrl $PingUrl
$testExit = $LASTEXITCODE
Write-Host ""
if ($testExit -ne 0) {
    Write-Host "The check reported the capture as NOT healthy." -ForegroundColor Yellow
    Write-Host "That is correct behaviour if the archiver is not running yet."
    Write-Host "Scheduling anyway -- it will go green once capture starts."
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"$script`" -PingUrl `"$PingUrl`"") `
    -WorkingDirectory $repo

# Repeat forever. -RepetitionDuration ([TimeSpan]::MaxValue) is the documented
# way to say "indefinitely"; a finite duration silently stops the watchdog after
# it elapses, which is the same shape of failure this is meant to catch.
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes) `
    -RepetitionDuration ([TimeSpan]::MaxValue)

$principalObj = New-ScheduledTaskPrincipal -UserId "SYSTEM" `
    -LogonType ServiceAccount -RunLevel Highest

# Same battery and time-limit overrides as the archiver task: the Task Scheduler
# defaults refuse to start on battery and stop the moment mains is unplugged,
# which would silence the watchdog exactly when it is most needed.
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Replacing existing task '$TaskName'."
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Principal $principalObj -Settings $settings `
    -Description "Reports SEPTA archiver capture health to a dead-man's-switch service every $EveryMinutes minutes." | Out-Null

Write-Host ""
Write-Host "Registered '$TaskName', every $EveryMinutes minutes." -ForegroundColor Green
Write-Host ""
Write-Host "Set the grace period at your ping service to about $($EveryMinutes * 3) minutes."
Write-Host "Shorter and a slow check or a brief network blip pages you for nothing;"
Write-Host "longer and a real stop goes unnoticed for most of an hour."
Write-Host ""
Write-Host "Test the alert end to end before you rely on it: disable this task,"
Write-Host "wait out the grace period, and confirm the alert actually reaches your"
Write-Host "phone. An untested alert is not monitoring."
Write-Host ""
Write-Host "Remove later with:  .\scripts\install_watchdog_task.ps1 -Uninstall"
