<#
.SYNOPSIS
    Run the SEPTA GTFS-RT archiver unattended on Windows.

.DESCRIPTION
    Windows equivalent of run_archiver.sh. Handles the four things that
    otherwise silently lose a night of data:

      1. A wrong endpoint URL producing a healthy-looking but empty run.
      2. The machine sleeping.
      3. The archiver dying with nobody to restart it.
      4. The repo sitting in OneDrive, where sync churn on thousands of small
         files can corrupt or evict an archive that cannot be re-collected.

    Also runs the daily static-feed snapshot and archive compaction at the UTC
    date rollover, so storage stays at ~49 MB/day instead of ~590 MB/day.

.EXAMPLE
    .\scripts\run_archiver.ps1 -Verify
    Check the feed works, then exit. Do this first.

.EXAMPLE
    .\scripts\run_archiver.ps1
    Verify, then archive until you press Ctrl-C.

.NOTES
    If Windows blocks the script, run it as:
        powershell -ExecutionPolicy Bypass -File .\scripts\run_archiver.ps1
#>
[CmdletBinding()]
param(
    [switch]$Verify,
    [int]$IntervalSeconds = 20,
    [string]$Python = "python"
)

$ErrorActionPreference = "Continue"
Set-Location (Split-Path -Parent $PSScriptRoot)

$logDir = "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("archiver-{0}.log" -f (Get-Date -Format "yyyyMMddTHHmmssZ"))

function Say([string]$msg) {
    Write-Host $msg
    Add-Content -Path $log -Value $msg
}

function Count-Parquet {
    if (-not (Test-Path "data\raw\rt")) { return 0 }
    @(Get-ChildItem -Path "data\raw\rt" -Filter *.parquet -Recurse -ErrorAction SilentlyContinue).Count
}

# --- cloud-sync warning ---------------------------------------------------
# OneDrive is the default location for Documents on most Windows installs, and
# Files On-Demand can evict local copies to save space. On an archive that
# cannot be re-collected, that is data loss with no error message.
$cwd = (Get-Location).Path
if ($cwd -match 'OneDrive|Dropbox|Google Drive|iCloud') {
    Say "WARNING: this repo is inside a cloud-synced folder:"
    Say "         $cwd"
    Say "         Sync churn on thousands of small parquet files can corrupt them,"
    Say "         and OneDrive Files On-Demand may evict them locally."
    Say "         Move the repo somewhere local (e.g. C:\septa) and sync a daily"
    Say "         archive instead. Continuing in 10s..."
    Start-Sleep -Seconds 10
}

# --- 1. verify the feed actually works ------------------------------------
Say "Verifying the feed (one poll)..."
$before = Count-Parquet
& $Python -m ingest.archive_rt --once 2>&1 | Tee-Object -FilePath $log -Append
$after = Count-Parquet

if ($after -le $before) {
    Say ""
    Say "FAILED: no data captured. Do not leave this running overnight."
    Say "The endpoint URLs in config.py came from documentation, not a live"
    Say "request, so one is probably stale. Check https://www3.septa.org/developer/"
    Say "and fix RT_ENDPOINTS in config.py, then re-run this script."
    Say ""
    Say "Quick alternative: the TransitViewAll JSON feed needs no protobuf --"
    Say "  $Python -m ingest.archive_rt --once --feeds transitview"
    exit 1
}
Say "OK: feed is live and writing parquet."
if ($Verify) { Say "Verify-only, exiting."; exit 0 }

# --- 2. keep the machine awake --------------------------------------------
# SetThreadExecutionState tells Windows this process needs the system up.
# ES_CONTINUOUS (0x80000000) makes it persist until cleared;
# ES_SYSTEM_REQUIRED (0x1) blocks idle sleep.
#
# IMPORTANT: this does NOT override the lid-close action on a laptop. Closing
# the lid runs a separate power policy and will sleep the machine regardless.
# Set lid-close to "Do nothing" while plugged in, or leave the lid open.
if (-not ("PowerKeepAwake" -as [type])) {
    Add-Type -Namespace Native -Name PowerKeepAwake -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError = true)]
public static extern uint SetThreadExecutionState(uint esFlags);
'@ -ErrorAction SilentlyContinue
}
try {
    [Native.PowerKeepAwake]::SetThreadExecutionState(0x80000000 -bor 0x00000001) | Out-Null
    Say "Sleep suppressed while this window is open."
    Say "NOTE: closing a laptop lid still sleeps the machine — that is a separate"
    Say "      power setting. Set lid-close to 'Do nothing' (plugged in), or"
    Say "      leave the lid open. Stay on AC power."
} catch {
    Say "Could not suppress sleep ($($_.Exception.Message))."
    Say "Set Settings > System > Power > Screen and sleep to Never before leaving it."
}

# --- 3. daily maintenance --------------------------------------------------
$stampFile = ".last_maintenance"
function Invoke-DailyMaintenance {
    $today = (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd")
    if ((Test-Path $stampFile) -and ((Get-Content $stampFile -Raw).Trim() -eq $today)) { return }

    Say "daily maintenance for $today"
    # Content-addressed; a no-op on most days.
    & $Python -m ingest.archive_static 2>&1 | Tee-Object -FilePath $log -Append
    # Compaction skips today by default, so it only touches completed days.
    # No -delete-source: reclaiming space is a decision made after looking at
    # the numbers, not something a background loop does unattended.
    & $Python -m ingest.compact 2>&1 | Tee-Object -FilePath $log -Append
    Set-Content -Path $stampFile -Value $today
}

# --- 4. restart on crash ---------------------------------------------------
Say "Archiving to $cwd\data\raw\rt — Ctrl-C to stop. Log: $log"
Say "Daily: static snapshot + compaction run automatically at the UTC date rollover."

$fails = 0
try {
    while ($true) {
        Invoke-DailyMaintenance
        & $Python -m ingest.archive_rt --interval $IntervalSeconds 2>&1 |
            Tee-Object -FilePath $log -Append
        if ($LASTEXITCODE -eq 0) { Say "archiver exited cleanly"; break }

        $fails++
        # Back off so a persistent failure does not spin, but keep retrying --
        # outages end and the data is unrepeatable.
        $wait = if ($fails -lt 6) { $fails * 10 } else { 60 }
        Say "archiver exited $LASTEXITCODE (failure #$fails); restarting in ${wait}s"
        Start-Sleep -Seconds $wait
    }
}
finally {
    # Release the sleep suppression so the machine can rest once we stop.
    try { [Native.PowerKeepAwake]::SetThreadExecutionState(0x80000000) | Out-Null } catch {}
    Say "stopped"
}
