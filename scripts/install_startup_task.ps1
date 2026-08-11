# Register the archiver as a Scheduled Task so it survives reboots.
#
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_startup_task.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_startup_task.ps1 -Uninstall
#
# Must be run from an ELEVATED PowerShell (Run as administrator).
#
# WHY THIS EXISTS
# A foreground PowerShell window does not survive a reboot, and Windows reboots
# itself for updates. A machine that has been switched off for months will pull
# down a large update backlog and restart, sometimes more than once, usually
# overnight -- which is exactly the window this project cannot re-collect. After
# such a restart the archiver is simply gone, and nothing says so.
#
# THE TASK SCHEDULER DEFAULTS THAT MATTER
# Three defaults would each silently defeat this on a laptop:
#   * StopIfGoingOnBatteries  - stops the task the moment mains is unplugged
#   * DisallowStartIfOnBatteries - refuses to start it at all on battery
#   * ExecutionTimeLimit 3 days - kills a long-running task mid-capture
# All three are overridden below. The first two are the same class of mistake as
# the AC-only sleep timeout that already cost this project two days of capture.
#
# Same style constraints as the other .ps1 here: no here-strings, no Add-Type,
# no P/Invoke, stored CRLF.

[CmdletBinding()]
param(
    [string]$TaskName = "SeptaArchiver",
    [int]$IntervalSeconds = 20,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot

function Fail([string]$msg) {
    Write-Host ""
    Write-Host "STOPPED: $msg" -ForegroundColor Red
    exit 1
}

# --- elevation -------------------------------------------------------------
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host ""
    Write-Host "This needs an elevated PowerShell." -ForegroundColor Red
    Write-Host "Right-click Windows PowerShell, choose 'Run as administrator', then:"
    Write-Host "  cd $repo"
    Write-Host "  powershell -ExecutionPolicy Bypass -File .\scripts\install_startup_task.ps1"
    Fail "not running as administrator."
}

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed scheduled task '$TaskName'." -ForegroundColor Green
        Write-Host "The archiver keeps running until the machine restarts or you stop it."
    } else {
        Write-Host "No scheduled task named '$TaskName'."
    }
    exit 0
}

# --- prerequisites ----------------------------------------------------------
$venvPy = Join-Path $repo ".venv\Scripts\python.exe"
$runner = Join-Path $repo "scripts\run_archiver.ps1"
if (-not (Test-Path $venvPy)) { Fail "$venvPy not found. Run scripts\bootstrap_host.ps1 first." }
if (-not (Test-Path $runner)) { Fail "$runner not found. Is $repo the septa repo?" }

# --- build the task ---------------------------------------------------------
# Runs as SYSTEM: no stored password, no logged-in user required, starts before
# anyone signs in. The archiver only writes files and makes outbound HTTP, so it
# needs nothing from a user profile.
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"$runner`" " +
               "-Python `"$venvPy`" -IntervalSeconds $IntervalSeconds") `
    -WorkingDirectory $repo

# 60s delay so networking is up before the first poll. A failed first poll is
# harmless -- the runner retries with backoff -- but this keeps the log readable.
$trigger = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = "PT60S"

$principalObj = New-ScheduledTaskPrincipal -UserId "SYSTEM" `
    -LogonType ServiceAccount -RunLevel Highest

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Replacing existing task '$TaskName'."
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Principal $principalObj -Settings $settings `
    -Description "SEPTA GTFS-RT archiver. Captures the pre-change bus network; the capture cannot be repeated after 2026-08-23." | Out-Null

Write-Host ""
Write-Host "Registered '$TaskName' to start at boot." -ForegroundColor Green
Write-Host "  runs as    : SYSTEM (no login needed)"
Write-Host "  on battery : starts and keeps running"
Write-Host "  time limit : none"
Write-Host "  on failure : restarts every minute"
Write-Host ""
Write-Host "Start it now without rebooting:"
Write-Host "  Start-ScheduledTask -TaskName $TaskName"
Write-Host ""
Write-Host "Then confirm it is really capturing:"
Write-Host "  .venv\Scripts\python.exe -m scripts.check_capture"
Write-Host ""
Write-Host "If you also leave a manual archiver window running, both will poll." -ForegroundColor Yellow
Write-Host "That is safe -- duplicate polls dedupe losslessly -- but check_capture"
Write-Host "will show roughly double the file count. Prefer one or the other."
Write-Host ""
Write-Host "Remove it later with:  .\scripts\install_startup_task.ps1 -Uninstall"
