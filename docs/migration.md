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
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap_host.ps1
```

`bootstrap_host.ps1` does the whole setup and stops with something actionable at
each thing that has actually cost this project capture time: no Python 3.10+, a
failed `pyarrow` wheel, a repo sitting inside OneDrive, an endpoint that returns
nothing. It builds the venv, installs dependencies, proves the live feed writes
parquet, and disables idle sleep on **both** AC and battery. Add `-Start` to
launch the archiver straight afterwards.

No git on the old laptop? Copy the repo folder across on a USB stick instead and
run the same command — the script only needs the repo, not git. Do not copy
`.venv`; it hardcodes paths and Python version. Copying `data/` is unnecessary
too, and step 3 is the correct way to bring the archive over.

Still plug it in: with sleep disabled, a machine on battery runs flat rather
than suspending.

### 1b. Make it survive reboots

A foreground PowerShell window does not survive a restart, and **Windows restarts
itself for updates**. A machine that has been switched off for months pulls down
a large update backlog and reboots, sometimes more than once, usually overnight
— exactly the window this project cannot re-collect. After that restart the
archiver is gone and nothing announces it.

From an **elevated** PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_startup_task.ps1
Start-ScheduledTask -TaskName SeptaArchiver
```

This registers the archiver to run at boot as SYSTEM, so it starts before anyone
signs in. It also overrides three Task Scheduler defaults that would each
silently defeat it on a laptop: `DisallowStartIfOnBatteries`,
`StopIfGoingOnBatteries`, and the 3-day `ExecutionTimeLimit`. The first two are
the same class of mistake as the AC-only sleep timeout that already cost this
project two days.

Worth doing on the same trip: **pause Windows Update** through 2026-08-23 in
Settings → Windows Update. The startup task means a reboot costs minutes rather
than the rest of the run, but not rebooting at all during the pre-period is
better still.

Uninstall later with `.\scripts\install_startup_task.ps1 -Uninstall`.

### 1c. Get told when it stops

Both times this capture stopped, nothing looked wrong. The process was alive,
the log had no errors, the file count climbed whenever anyone looked. What was
missing was not an easier way to check but being told without checking.

Create a check at a dead-man's-switch service (healthchecks.io free tier is
enough) and register the watchdog with its ping URL, from an **elevated**
PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_watchdog_task.ps1 -PingUrl https://hc-ping.com/<uuid>
```

Every 10 minutes it runs `check_capture --quiet` and pings only when the archive
is genuinely still growing; when it is not, it pings `/fail` for an immediate
alert. The signal that matters most is **silence** — that covers everything
which stops the check itself from running, including the machine sleeping, the
battery dying, Windows rebooting, and wifi dropping. Set the grace period to
about 30 minutes.

The ping URL is a credential: anyone holding it can report this capture healthy.
It is passed as a parameter and lives in the task definition. **Never commit it**
— this repo is public.

**Test the alert end to end before relying on it.** Disable the task, wait out
the grace period, and confirm the alert reaches your phone. An untested alert is
not monitoring.

### 1d. Checking by hand, from another machine

```powershell
python -m scripts.check_capture --root \\OLDLAPTOP\septa\data\raw --quiet
```

Needs file sharing on the capture host and the same network. Note that an
unreachable share and a dead archiver look identical from the far side, which is
why this supplements the watchdog rather than replacing it.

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

Stop the archiver on **this** laptop (Ctrl-C). The new host keeps running
throughout — that is the point of the overlap.

Copy **only the raw poll directories**. A USB drive is the path of least
resistance; setting up SMB between two home laptops is more friction than this
step deserves.

```powershell
# on the old host: stage onto a USB drive (E: here)
robocopy C:\septa\data\raw\rt E:\septa-archive\rt /E /XF "*-????-??-??.parquet"
```

```powershell
# on the new host: merge it in
robocopy E:\septa-archive\rt C:\septa\data\raw\rt /E /XF "*-????-??-??.parquet"
```

`/XF` excludes the compacted per-day files, which is the collision described
above — they are regenerated from raw in a moment. `robocopy` merges into
existing `dt=*` directories rather than replacing them, which is what makes the
two hosts' polls land side by side.

Then on the new host, drop any compacted files and rebuild them from the merged
raw archive:

```powershell
# look first -- this deletes from an archive that cannot be recollected
Get-ChildItem C:\septa\data\raw\rt -Recurse -Filter "*-????-??-??.parquet"
```

Every path listed should sit directly under a feed directory and be named
`<feed>-YYYY-MM-DD.parquet`. Raw poll files live one level deeper, inside
`dt=*`, and are named `<feed>-YYYYMMDDTHHMMSSZ.parquet` — no dashes in the
timestamp, so they cannot match this pattern. If anything under a `dt=` folder
appears in that list, stop and work out why before deleting.

```powershell
Get-ChildItem C:\septa\data\raw\rt -Recurse -Filter "*-????-??-??.parquet" | Remove-Item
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
