# Moving the archiver to a dedicated host

The GTFS-RT capture is the only irreplaceable thing in this project: after
**2026-08-23** the pre-change network stops existing and no amount of later work
recovers it. This is the procedure for moving it without losing coverage.

Verified against the real archive on 2026-08-10, not against synthetic rows.

---

## The one thing that will bite you

**Merge the raw per-poll files, then compact. Never compact on both machines and
merge the results.**

Dedup keys on the bus's own report time, not the poll time, so two hosts polling
the same feed on different schedules collapse to exactly the same set of
observations. Measured on real capture:

| feed | one host | two hosts, overlapping |
|---|---|---|
| vehicle_positions | 9,955 raw → 6,750 | 19,910 raw → **6,750** |
| trip_updates | 359,781 raw → 168,562 | 719,562 raw → **168,562** |
| service_alerts | 10,535 raw → 522 | 21,070 raw → **522** |

Overlap is free. But compaction drops `fetched_at` and replaces it with
`first_seen`/`last_seen`, so an already-compacted file can never be deduped
against another one. Compacting each host separately and concatenating gives
**exact duplication** — 13,500 rows instead of 6,750, and nothing downstream
will tell you.

`run_archiver.ps1` runs `ingest.compact` automatically once a day, so if both
machines run for more than a day this is the default path, not an edge case.

Two consequences:

1. Never pass `--delete-source` until after the merge is done and verified. The
   runner does not, and must not be changed to.
2. Compacted day files (`<feed>/<feed>-YYYY-MM-DD.parquet`) have the **same path
   on both machines**. Copying one tree over the other silently overwrites them.
   Delete them on the merged host and recompact from raw instead — the raw
   per-poll files under `dt=*/` are the source of truth.

---

## Procedure

Overlap is free, so start the new host **before** stopping the old one.

### 1. On the new host — set it up and start capturing

```powershell
git clone https://github.com/patrick222-dotcom/septa-research C:\septa
cd C:\septa
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m ingest.archive_rt --once          # prove the feed works before leaving it
powershell -ExecutionPolicy Bypass -File .\scripts\run_archiver.ps1 -Python C:\septa\.venv\Scripts\python.exe
```

The runner now disables idle sleep on **both** AC and battery, and warns if it
is running unplugged. Still plug it in: with sleep disabled, on battery the
machine runs until it dies rather than suspending.

Docker is an alternative (`docker compose up -d`, `restart: unless-stopped`
survives host reboots) but only worth it if Docker is already working on that
machine. On an old laptop, Docker Desktop is usually more setup than the
problem deserves. Prefer native + a Task Scheduler entry at startup.

### 2. Confirm the new host is really capturing

```powershell
python -m scripts.check_capture
```

Read the `continuity` block, not the file count. It reports uptime, every gap
over 90s, and AM/PM peak coverage, and exits non-zero when the capture is stale
— so it also works as a scheduled watchdog. A live process proves nothing: on a
Modern Standby machine the host suspends without killing the archiver.

Let both hosts run in parallel for at least one full peak before cutting over.

### 3. Stop the old host, then merge

Stop the archiver on the old laptop (Ctrl-C), then copy **only the raw poll
directories**:

```powershell
# from the old host, onto the new one
robocopy C:\septa\data\raw\rt \\NEWHOST\septa\data\raw\rt /E /XF "*-????-??-??.parquet"
```

`/XF` excludes the compacted per-day files, which is the collision described
above. Then on the new host:

```powershell
Get-ChildItem C:\septa\data\raw\rt -Filter "*-????-??-??.parquet" | Remove-Item
python -m ingest.compact --dry-run
python -m ingest.compact
```

### 4. Verify before reclaiming any space

```powershell
python -m scripts.check_capture
```

Uptime across the handover window should have no gap. Only once that reads
clean is `--delete-source` safe, and there is no need to hurry it — the raw
archive is ~150 MB/day and the whole pre-period fits on any disk.

---

## Also worth doing: get a copy off the machine

Until this is done, the only copy of the capture is one laptop's SSD. Compacted,
the whole pre-period is a couple of hundred MB, which fits in free tiers
anywhere. Object storage (S3, Backblaze, Supabase Storage) is a good fit; a
second physical disk is fine too. This is not the same job as the archiver and
does not need the archiver's uptime.
