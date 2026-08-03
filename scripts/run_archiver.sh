#!/usr/bin/env bash
# Run the GTFS-RT archiver unattended, overnight, on a laptop.
#
#   ./scripts/run_archiver.sh            # verify, then run until you stop it
#   ./scripts/run_archiver.sh --verify   # just check the feed works, then exit
#
# Handles the three things that otherwise silently lose a night of data:
#   1. the machine sleeping when you close the lid
#   2. the archiver dying and nobody restarting it
#   3. a wrong endpoint URL producing zero files while looking healthy
#
# Ctrl-C stops it cleanly. Data lands in data/raw/rt/.

set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

LOG_DIR="logs"; mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/archiver-$(date -u +%Y%m%dT%H%M%SZ).log"
PY="${PYTHON:-python3}"

say() { printf '%s\n' "$*" | tee -a "$LOG"; }

# --- OneDrive / iCloud warning -------------------------------------------
# Sync clients choke on thousands of small files appearing per hour, and some
# evict local copies to save space -- which corrupts an archive you cannot
# re-collect. Keep the working directory OUT of a synced folder and upload
# batched snapshots later instead.
case "$(pwd)" in
  *OneDrive*|*Dropbox*|*"Google Drive"*|*iCloud*)
    say "WARNING: this repo is inside a cloud-synced folder."
    say "         Sync churn on thousands of small parquet files can corrupt"
    say "         or evict them. Move the repo somewhere local (e.g. ~/septa)"
    say "         and sync a daily archive instead. Continuing in 10s..."
    sleep 10
    ;;
esac

# --- 1. verify the feed actually works ------------------------------------
say "Verifying the feed (one poll)..."
before=$(find data/raw/rt -name '*.parquet' 2>/dev/null | wc -l | tr -d ' ')
$PY -m ingest.archive_rt --once 2>&1 | tee -a "$LOG"
after=$(find data/raw/rt -name '*.parquet' 2>/dev/null | wc -l | tr -d ' ')

if [ "$after" -le "$before" ]; then
  say ""
  say "FAILED: no data captured. Do not leave this running overnight."
  say "The endpoint URLs in config.py came from documentation, not a live"
  say "request, so one is probably stale. Check https://www3.septa.org/developer/"
  say "and fix RT_ENDPOINTS in config.py, then re-run this script."
  say ""
  say "Quick alternative: the TransitViewAll JSON feed needs no protobuf --"
  say "  $PY -m ingest.archive_rt --once --feeds transitview"
  exit 1
fi
say "OK: feed is live and writing parquet."
[ "${1:-}" = "--verify" ] && { say "Verify-only, exiting."; exit 0; }

# --- 2. keep the machine awake --------------------------------------------
# Without this, closing the lid suspends the process and the night is lost.
WRAP=()
case "$(uname -s)" in
  Darwin)
    # -i idle, -m disk, -s system. Lid-closed still sleeps on battery, so
    # STAY PLUGGED IN. With power connected this keeps polling.
    WRAP=(caffeinate -ims)
    say "macOS: wrapping in caffeinate. KEEP THE CHARGER CONNECTED --"
    say "       on battery, closing the lid sleeps anyway."
    ;;
  Linux)
    if command -v systemd-inhibit >/dev/null 2>&1; then
      WRAP=(systemd-inhibit --what=idle:sleep --why="SEPTA RT archive")
      say "Linux: inhibiting sleep via systemd-inhibit."
    fi
    ;;
esac

# --- 3. daily maintenance -------------------------------------------------
# Snapshot the static feed and compact yesterday's polls. Folded into this
# script rather than left to cron: an archive that silently stops being
# maintained is how 590 MB/day quietly becomes a disk-full outage, and asking
# for a separate cron setup is one more step to forget.
maybe_daily() {
  local stamp=".last_maintenance" today
  today=$(date -u +%F)
  [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$today" ] && return 0

  say "daily maintenance for $today"
  # Static feed is versioned and content-addressed; a no-op most days.
  $PY -m ingest.archive_static 2>&1 | tee -a "$LOG" || say "  static snapshot failed (continuing)"
  # Compaction skips today by default, so it only touches completed days.
  # Not passing --delete-source: reclaiming space is a decision you make after
  # looking at the numbers, not something a background loop does to an archive
  # that cannot be re-collected.
  $PY -m ingest.compact 2>&1 | tee -a "$LOG" || say "  compaction failed (continuing)"
  echo "$today" > "$stamp"
}

# --- 4. restart on crash --------------------------------------------------
say "Archiving to $(pwd)/data/raw/rt — Ctrl-C to stop. Log: $LOG"
say "Daily: static snapshot + compaction run automatically at the date rollover."
trap 'say "stopped by user"; exit 0' INT TERM

fails=0
while true; do
  maybe_daily
  "${WRAP[@]}" $PY -m ingest.archive_rt --interval 20 2>&1 | tee -a "$LOG"
  rc=${PIPESTATUS[0]}
  [ "$rc" -eq 0 ] && { say "archiver exited cleanly"; break; }

  fails=$((fails + 1))
  # Back off so a persistent failure (network down, bad URL) doesn't spin,
  # but keep retrying -- outages end and the data is unrepeatable.
  wait_s=$(( fails < 6 ? fails * 10 : 60 ))
  say "archiver exited rc=$rc (failure #$fails); restarting in ${wait_s}s"
  sleep "$wait_s"
done
