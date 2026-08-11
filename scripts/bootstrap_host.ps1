# Prepare a fresh Windows machine to run the SEPTA GTFS-RT archiver.
#
#   powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap_host.ps1
#
# Checks the prerequisites, builds the venv, installs dependencies, and proves
# the feed actually returns data -- before you walk away from the machine. Every
# failure below is one that has cost this project capture time, so each one stops
# here with something you can act on rather than a traceback.
#
# Same style constraints as run_archiver.ps1: no here-strings, no Add-Type, no
# P/Invoke. Windows PowerShell 5.1 mis-parses here-strings in LF-only files and
# blames innocent lines. .gitattributes forces CRLF for .ps1; the script stays
# simple so a stray checkout setting cannot break it again.

[CmdletBinding()]
param(
    [switch]$Start,                  # start the archiver when setup succeeds
    [int]$IntervalSeconds = 20
)

$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

function Fail([string]$msg) {
    Write-Host ""
    Write-Host "STOPPED: $msg" -ForegroundColor Red
    exit 1
}
function Step([string]$msg) { Write-Host ""; Write-Host "== $msg" -ForegroundColor Cyan }
function Ok([string]$msg)   { Write-Host "   OK: $msg" -ForegroundColor Green }
function Warn([string]$msg) { Write-Host "   !  $msg" -ForegroundColor Yellow }

Write-Host "SEPTA archiver host setup"
Write-Host "repo: $repo"

# --- 1. is this actually the repo -----------------------------------------
Step "Checking the repo"
if (-not (Test-Path (Join-Path $repo "ingest\archive_rt.py"))) {
    Fail "ingest\archive_rt.py not found. Run this from inside the septa repo."
}
Ok "repo layout looks right"

# A cloud-synced folder will quietly evict or corrupt thousands of small parquet
# files. On an archive that cannot be recollected that is silent data loss.
if ($repo -match "OneDrive|Dropbox|Google Drive|iCloud") {
    Warn "This repo is inside a cloud-synced folder:"
    Warn "  $repo"
    Warn "Move it somewhere local such as C:\septa before capturing."
}

# --- 2. find a usable Python ----------------------------------------------
Step "Looking for Python 3.10+"
$py = $null
$candidates = @("py", "python", "python3")
foreach ($c in $candidates) {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    if ($c -eq "py") { $probe = "py -3" } else { $probe = $c }
    $ver = & cmd /c "$probe -c ""import sys; print(sys.version_info[0]*100+sys.version_info[1])""" 2>$null
    if ($LASTEXITCODE -eq 0 -and $ver -match '^\d+$' -and [int]$ver -ge 310) {
        $py = $probe
        $shown = & cmd /c "$probe -c ""import sys; print(sys.version.split()[0])""" 2>$null
        Ok "found Python $shown via '$probe'"
        break
    }
}
if (-not $py) {
    Write-Host ""
    Write-Host "   No Python 3.10 or newer found." -ForegroundColor Red
    Write-Host "   Install it from https://www.python.org/downloads/windows/"
    Write-Host "   Tick 'Add python.exe to PATH' in the installer, then reopen"
    Write-Host "   PowerShell and run this script again."
    Fail "Python is required."
}

# --- 3. venv ---------------------------------------------------------------
Step "Building the virtual environment"
$venvPy = Join-Path $repo ".venv\Scripts\python.exe"
if (Test-Path $venvPy) {
    Ok ".venv already exists, reusing it"
} else {
    & cmd /c "$py -m venv .venv"
    if (-not (Test-Path $venvPy)) { Fail "venv creation failed. Check the output above." }
    Ok "created .venv"
}

Step "Installing dependencies (this is the slow part)"
& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Fail "pip install failed. If it broke on pyarrow, that usually means no prebuilt wheel for this Python version -- install Python 3.12 and rerun."
}
Ok "dependencies installed"

# --- 4. prove the feed works ----------------------------------------------
# The endpoint URLs were written from documentation. Discovering a stale one
# after leaving the machine overnight is how a pre-period gets lost.
Step "Verifying the live feed (one poll)"
function Get-ParquetCount {
    if (-not (Test-Path "data\raw\rt")) { return 0 }
    return @(Get-ChildItem -Path "data\raw\rt" -Filter "*.parquet" -Recurse -ErrorAction SilentlyContinue).Count
}
$before = Get-ParquetCount
& $venvPy -m ingest.archive_rt --once
$after = Get-ParquetCount
if ($after -le $before) {
    Write-Host ""
    Write-Host "   No data captured. Do not leave this running." -ForegroundColor Red
    Write-Host "   Check https://www3.septa.org/developer/ and fix RT_ENDPOINTS in config.py."
    Write-Host "   The TransitViewAll JSON feed needs no protobuf and is a quick check:"
    Write-Host "     .venv\Scripts\python.exe -m ingest.archive_rt --once --feeds transitview"
    Fail "the feed returned nothing."
}
Ok "feed is live and writing parquet ($($after - $before) new files)"

# --- 5. power ---------------------------------------------------------------
# The failure that cost this project two days: AC-only sleep timeouts on a
# laptop running on battery. On a Modern Standby machine the process survives
# the suspend, so nothing looks wrong from the outside.
Step "Power settings"
& powercfg /change standby-timeout-ac 0 2>&1 | Out-Null
& powercfg /change hibernate-timeout-ac 0 2>&1 | Out-Null
& powercfg /change standby-timeout-dc 0 2>&1 | Out-Null
& powercfg /change hibernate-timeout-dc 0 2>&1 | Out-Null
Ok "idle sleep disabled on AC and battery"
Warn "Lid-close is a separate policy. Set it to 'Do nothing', or leave the lid open."

$batt = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue
if ($batt -and $batt.BatteryStatus -eq 1) {
    Warn "Running on BATTERY ($($batt.EstimatedChargeRemaining)%). Sleep is now disabled,"
    Warn "so this will run the battery flat rather than suspending. PLUG IT IN."
} elseif ($batt) {
    Ok "on AC power ($($batt.EstimatedChargeRemaining)%)"
}

# --- 6. what to do next -----------------------------------------------------
Step "Ready"
Write-Host ""
Write-Host "Start the archiver:"
Write-Host "  powershell -ExecutionPolicy Bypass -File .\scripts\run_archiver.ps1 -Python $venvPy"
Write-Host ""
Write-Host "Then confirm it is really capturing, from a second window:"
Write-Host "  .venv\Scripts\python.exe -m scripts.check_capture"
Write-Host ""
Write-Host "Read the continuity block, not the file count. A live process proves"
Write-Host "nothing on a machine that can enter Modern Standby."
Write-Host ""
Write-Host "Handover procedure, including the compaction trap: docs\migration.md"

if ($Start) {
    Step "Starting the archiver"
    & powershell -ExecutionPolicy Bypass -File (Join-Path $repo "scripts\run_archiver.ps1") -Python $venvPy -IntervalSeconds $IntervalSeconds
}
