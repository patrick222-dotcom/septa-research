# Run the SEPTA GTFS-RT archiver unattended on Windows.
#
#   .\scripts\run_archiver.ps1 -Verify     check the feed works, then exit
#   .\scripts\run_archiver.ps1             verify, then archive until Ctrl-C
#
# If Windows blocks the script:
#   powershell -ExecutionPolicy Bypass -File .\scripts\run_archiver.ps1 -Verify
#
# Deliberately avoids here-strings, Add-Type P/Invoke, and redirection-lookalike
# characters in output. Windows PowerShell 5.1 mis-parses here-strings when a
# file has LF-only line endings, and the resulting errors point at innocent
# lines. .gitattributes now forces CRLF for .ps1, but the script stays simple so
# a stray checkout setting cannot break it again.

[CmdletBinding()]
param(
    [switch]$Verify,
    [int]$IntervalSeconds = 20,
    [string]$Python = "python"
)

$ErrorActionPreference = "Continue"
Set-Location (Split-Path -Parent $PSScriptRoot)

New-Item -ItemType Directory -Force -Path "logs" | Out-Null
$log = Join-Path "logs" ("archiver-{0}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"))

function Say([string]$msg) {
    Write-Host $msg
    Add-Content -Path $log -Value $msg
}

function Get-ParquetCount {
    if (-not (Test-Path "data\raw\rt")) { return 0 }
    $files = Get-ChildItem -Path "data\raw\rt" -Filter "*.parquet" -Recurse -ErrorAction SilentlyContinue
    return @($files).Count
}

# --- cloud-sync warning ---------------------------------------------------
# OneDrive is the default Documents location on most Windows installs, and
# Files On-Demand can evict local copies to reclaim space. On an archive that
# cannot be re-collected, that is silent data loss.
$cwd = (Get-Location).Path
if ($cwd -match "OneDrive|Dropbox|Google Drive|iCloud") {
    Say "WARNING: this repo is inside a cloud-synced folder:"
    Say "         $cwd"
    Say "         Sync churn on thousands of small parquet files can corrupt them,"
    Say "         and OneDrive Files On-Demand may evict them locally."
    Say "         Move the repo somewhere local such as C:\septa."
    Say "         Continuing in 10 seconds..."
    Start-Sleep -Seconds 10
}

# --- 1. verify the feed actually works ------------------------------------
Say "Verifying the feed (one poll)..."
$before = Get-ParquetCount
& $Python -m ingest.archive_rt --once 2>&1 | Tee-Object -FilePath $log -Append
$after = Get-ParquetCount

if ($after -le $before) {
    Say ""
    Say "FAILED: no data captured. Do not leave this running overnight."
    Say "The endpoint URLs in config.py came from documentation, not a live"
    Say "request, so one is probably stale. Check the SEPTA developer page at"
    Say "https://www3.septa.org/developer/ and fix RT_ENDPOINTS in config.py."
    Say ""
    Say "Quick alternative, the TransitViewAll JSON feed needs no protobuf:"
    Say "  $Python -m ingest.archive_rt --once --feeds transitview"
    exit 1
}
Say "OK: feed is live and writing parquet."
if ($Verify) {
    Say "Verify-only, exiting."
    exit 0
}

# --- 2. keep the machine awake --------------------------------------------
# powercfg rather than SetThreadExecutionState: no Add-Type, no P/Invoke, and
# it survives this window closing. Note this does NOT override the lid-close
# action, which is a separate power policy on Windows.
#
# AC *and* DC. An earlier version set only the AC timeouts, the laptop ran on
# battery, and the DC default of 45 min idle cost 90% of two days of capture
# that cannot be recollected. On a Modern Standby (S0) machine the process stays
# alive across the suspend, so nothing looks wrong from the outside.
Say "Disabling idle sleep on AC and battery..."
& powercfg /change standby-timeout-ac 0 2>&1 | Out-Null
& powercfg /change hibernate-timeout-ac 0 2>&1 | Out-Null
& powercfg /change standby-timeout-dc 0 2>&1 | Out-Null
& powercfg /change hibernate-timeout-dc 0 2>&1 | Out-Null
if ($LASTEXITCODE -eq 0) {
    Say "Idle sleep disabled on both AC and battery."
} else {
    Say "Could not change power settings automatically."
    Say "Set Settings, System, Power, Screen and sleep to Never before leaving it."
}
Say "IMPORTANT: closing a laptop lid still sleeps the machine. That is a separate"
Say "           setting. Choose 'Do nothing' for lid-close, or leave the lid open."

# Report the power source, because on battery this is a countdown regardless of
# the timeouts above: continuous polling drains a laptop in 3-6 hours.
$batt = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue
if ($batt -and $batt.BatteryStatus -eq 1) {
    Say ""
    Say "WARNING: running on BATTERY ($($batt.EstimatedChargeRemaining)% remaining)."
    Say "         Sleep is now disabled, so the machine will run until the battery"
    Say "         dies rather than suspending. PLUG IN before leaving this."
} elseif ($batt) {
    Say "On AC power ($($batt.EstimatedChargeRemaining)%)."
}

# --- 3. daily maintenance --------------------------------------------------
$stampFile = ".last_maintenance"
function Invoke-DailyMaintenance {
    $today = (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd")
    if (Test-Path $stampFile) {
        $seen = (Get-Content $stampFile -Raw).Trim()
        if ($seen -eq $today) { return }
    }
    Say "Daily maintenance for $today"
    # Content-addressed, so a no-op on most days.
    & $Python -m ingest.archive_static 2>&1 | Tee-Object -FilePath $log -Append
    # Compaction skips today by default, touching only completed days.
    # No delete-source flag: reclaiming space is a decision made after looking
    # at the numbers, not something a background loop does unattended.
    & $Python -m ingest.compact 2>&1 | Tee-Object -FilePath $log -Append
    Set-Content -Path $stampFile -Value $today
}

# --- 4. restart on crash ---------------------------------------------------
Say "Archiving to $cwd\data\raw\rt. Press Ctrl-C to stop. Log: $log"
Say "Daily static snapshot and compaction run automatically at the UTC rollover."

$fails = 0
while ($true) {
    Invoke-DailyMaintenance
    & $Python -m ingest.archive_rt --interval $IntervalSeconds 2>&1 | Tee-Object -FilePath $log -Append
    if ($LASTEXITCODE -eq 0) {
        Say "Archiver exited cleanly."
        break
    }
    $fails = $fails + 1
    # Back off so a persistent failure does not spin, but keep retrying.
    # Outages end, and the data is unrepeatable.
    if ($fails -lt 6) { $wait = $fails * 10 } else { $wait = 60 }
    Say "Archiver exited $LASTEXITCODE (failure $fails). Restarting in $wait seconds."
    Start-Sleep -Seconds $wait
}
