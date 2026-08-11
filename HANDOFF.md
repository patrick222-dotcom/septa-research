# Handoff — state as of 2026-08-08

Written for a fresh session that has **local machine access** plus this repo.
Read this first; it captures what a previous session (repo access only, no
shell on the user's machine) established, and what it could not.

---

## 1. What this project is

An independent analysis of SEPTA's New Bus Network, built from open data rather
than from the study's own framing. Public repo:
<https://github.com/patrick222-dotcom/septa-research>

**The hard deadline: 2026-08-23**, when Phase 1 of the New Bus Network takes
effect. Real-time observations of the *pre-change* network cannot be collected
after that date. Everything else can wait.

---

## 2. Machine state (the user's laptop)

| | |
|---|---|
| OS | Windows (not macOS — the bash runner does not apply) |
| Repo | `C:\septa` |
| Python | 3.14, venv at `C:\septa\.venv` |
| Shell | Windows PowerShell 5.1 |
| Docker | not installed here; an old laptop is a candidate host |

Every session must `cd C:\septa` **and** activate the venv, or imports fail
with `ModuleNotFoundError: No module named 'pandas'`. Suggested profile helper:

```powershell
function septa { Set-Location C:\septa; .\.venv\Scripts\Activate.ps1 }
```

### Archiver status

**Started 2026-08-08 21:33 local**, running in a foreground PowerShell window:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_archiver.ps1 -Python C:\septa\.venv\Scripts\python.exe
```

Polling all three feeds every 20s. Confirm it is alive with
`python -m scripts.check_capture` from a *second* window — file count and poll
count must both be climbing. A stalled poller looks identical to a healthy one
from the outside, which is why the Docker healthcheck tests file mtime rather
than process liveness.

**It will not survive the night unplugged.** `powercfg /change
standby-timeout-ac 0` was applied — AC only. On battery Windows uses its default
idle timeout, and the battery drains in 3–6 hours under continuous polling.
See §6.

### Update 2026-08-10: it did not survive, and liveness was not the signal

Measured over the 48.3 h since the runner started: **5.1 h captured, 10.5%
uptime**. AM peak (6–9am) coverage was **zero minutes across all three days**;
PM peak 20%. Largest single gap 22.9 h.

The process stayed up the whole time — PID alive, CPU accumulating, writing
parquet on demand. The laptop was on **battery**, where `standby-timeout-dc` is
45 min and was never touched. It is a Modern Standby (S0 low power idle) machine
with no S3, so it suspends without the process ever dying. `check_capture.py`
cannot see this: it reads only the last 200 files, so a resumed archiver looks
identical to one that never stopped. Continuity has to be measured from filename
timestamps across the whole archive, not from the tail.

Fix applied: mains power. `standby-timeout-ac` is already 0 and lid-close is
already "Do nothing" on both AC and DC, so plugging in is sufficient — the DC
`powercfg` lines in §6 are only needed if it must run unplugged.

---

## 3. Verified against real data

These were unknown or unverified until the user ran things on real hardware.

- **All GTFS-RT endpoints are correct.** First live poll returned 560
  vehicle_positions, 20,860 trip_updates, 381 service_alerts. Every URL in
  `config.py` had been written from documentation and never tested.
- **`occupancy_status` is populated on 59% of rows** — but the missing 41% is
  not random, and the strong version of H8 has to be scoped accordingly. See
  [`docs/occupancy-coverage.md`](docs/occupancy-coverage.md): reporting is
  all-or-nothing per vehicle (no bus reports intermittently), so it is APC
  equipment following vehicle assignment. 44 of 130 routes observed in an AM
  peak carried no occupancy at all, including Phase-1 routes 62 and 106.
  Crowding is directly measurable before and after the change **on the routes
  that are instrumented**, and inferred everywhere else.
- **All seven Phase-1 routes exist in the current schedule**, so the 2025 budget
  cuts were reversed and a pre-period exists for all of them.
- **Volume is ~185 MB/day raw**, well under the 590 MB simulated estimate (554
  buses, not the 1,200 assumed). Roughly 15 MB/day after compaction.

### Phase-1 service levels — trips per week in the current feed

| Route | Trips | vs system median (212) |
|---|---|---|
| 89 | 148 | 70% |
| 47M | 79 | 37% |
| 106 | 62 | 29% |
| 35 | 45 | 21% |
| 62 | 8 | 4% |
| 80 | 7 | 3% |
| 78 | 2 | 1% |

**This splits Phase 1 into two classes and the distinction matters.** 89/47M/
106/35 are real routes where elimination has consequences. 62/78/80 are husks —
route 78 runs two trips total. Treating all seven as one group will get an
argument dismissed on the first table like this one.

It weakens the strong form of H7 (these are not viable routes being unfairly
cut) but sharpens the actual claim: a route at 1–4% of median service produces
near-zero ridership *by construction*, so "we cut it because ridership is low"
describes a condition SEPTA created and declined to reverse. The open question
is what 78's service level was in Fall 2019 versus 2 trips now —
`analysis/recovery.py` is built to answer exactly that and needs the stop-level
ridership file.

Also note: 62/78/80 will produce almost no observations, so the before/after
natural experiment effectively covers **four routes**, not seven.

---

## 4. Bugs found by running on real hardware

Both were invisible to the previous session, which had no PowerShell and no
network route to septa.org. Worth knowing as a warning about what else may be
untested.

1. **PowerShell parse failure.** The runner was committed with LF-only line
   endings and contained an `Add-Type` here-string. Windows PowerShell cannot
   reliably find a here-string terminator without CRLF, so the parser
   desynchronised and reported errors on innocent lines. Fixed via
   `.gitattributes` (`*.ps1 text eol=crlf`), by storing the blob as CRLF, and by
   removing here-strings, `Add-Type`, P/Invoke, and `try/finally` entirely.
2. **SEPTA's GTFS is a zip of zips.** `gtfs_public.zip` contains
   `google_bus.zip` and `google_rail.zip` with no `.txt` at the top level.
   `load_gtfs` assumed flat, so **H2, H6 and H8 were all silently broken against
   the real feed**. Fixed; `load_gtfs(path, feed="bus"|"rail")` now handles
   directory, flat zip, and nested zip.

3. **`run_archiver.ps1` only disabled AC sleep.** Lines 82–83 set
   `standby-timeout-ac` and `hibernate-timeout-ac`; nothing set the DC
   equivalents, and the machine ran on battery. Cost: 90% of two days of
   irreplaceable pre-period capture. See §2.
4. **H2 was overstated 3.8x by two GTFS assumptions.** `analysis/speed.py`
   loaded `service_id` and `shape_dist_traveled` and then used neither.
   - *Annualization.* `trips_per_day` counted weekday + Saturday + Sunday trips
     as one day (11,913 / 8,511 / 7,004 in this feed), then multiplied by a flat
     300 service days — annualizing weekend service as if it ran daily. Now
     annualized per service kind (251/52/62), with calendar_dates-only service
     at its true date count rather than 251 (a 126x error on that subset).
   - *Rail-substitution buses.* Eight `route_type 3` routes are replacements for
     closed rail — the NHSL shuttle, the 101/102 trolley buses, the subway OWL
     buses, two Regional Rail shuttles. Their runtimes are set by rail
     connections and layover, not traffic. The NHSL shuttle alone held five of
     the top twenty slow segments. Now excluded by default.
   - *Not* a bug, though it looked like one: `shape_dist_traveled` is in
     **kilometres**, and implied circuity between adjacent stops is 1.004, so
     the original haversine distances were right to within 0.4%. The module now
     detects the unit rather than assuming, because reading km as miles is a
     silent 1.61x on every distance.

Cosmetic, not a bug: PowerShell renders Python's stderr logging as
`NativeCommandError` blocks. Archiving continues underneath.

Fixed, was the known flake: `test_archive_static.py::
test_index_never_outgrows_files_on_disk`. It failed when two forced snapshots
landed either side of a second boundary, and it was right to. Snapshot
filenames were built from the clock, so a forced re-store of bytes already held
wrote a *second* copy under a fresh timestamp — a file the content-addressed
index never listed. Whether the archive stayed consistent came down to which
side of a second the run landed on. Storage is now addressed by content in fact
and not only in name: a re-store rewrites the file those bytes are already in,
located by hash on disk so it holds even if `index.json` is lost, and the
original capture time survives rather than being restamped. Existing snapshots
need no migration. The tests now drive a fake clock that advances on every
reading, which is the case that used to fail.

---

## 5. The argument

Started as "the consultants biased the data." That version loses — TransitCenter
independently validated the equity outcomes in 2024. The defensible version is
about **scope**: cost-neutrality, boardings-as-objective, and speed-treated-as-
fixed each constrained the study's answer before any data was gathered.

| | Hypothesis | Module | State |
|---|---|---|---|
| H1 | Boardings cannot distinguish absent from suppressed demand | `analysis/suppression.py` | built, needs ridership data |
| H2 | Speed is the free lever, scoped out | `analysis/speed.py` | **run 2026-08-10: 214,917 bus-hours/yr** |
| H3 | Transfer penalty hits off-peak, hidden by peak-hour averages | — | not built, needs r5/OTP |
| H4 | Network calibrated to peak commutes, not shift work | — | not built, needs LODES |
| H5 | The 2025 shock invalidated the design baseline | — | not built |
| H6 | Transit uncompetitive with driving for needed trips | `analysis/unmet_demand.py` | built, needs block-group data |
| H7 | **81% of NBN eliminations were already cut in 2025** | `analysis/recovery.py` | overlap proven, recovery test needs ridership |
| H8 | Receiving routes cannot absorb displaced riders; crowding *lowers* boardings | `analysis/absorption.py`, `analysis/occupancy.py` | **SEPTA names route 9 as the alternative for 35 and 62; first rider count on it is a standing load** |

**H7 and H8 are the strongest**, and both came from the user's route-level
knowledge rather than from the data. The H7 overlap runs with no data at all:
`python -m analysis.recovery`.

Three circularities, which is the through-line:
1. Cut a route → ridership falls → cite the fall as justification (H1, H7).
2. A full bus passes people by → boardings *fall* → the corridor looks
   adequately served (H8).
3. People live where they can get to, so land use is endogenous to the network
   (H6). The August 23 cutover is the exogenous variation that breaks this —
   which is the real reason the archive matters.

**Design note:** this is a natural experiment, not an A/B test. Assignment was
not random. Analyse as difference-in-differences with routes not changing until
2027 as comparison, and verify parallel trends on the pre-period — which is why
pre-period *length* is doing statistical work, not just existing.

---

## 6. Immediate actions

### Highest priority — keep the capture alive

The laptop is the wrong long-term host. If it only runs when the user is at the
desk, coverage is systematically weekday-daytime and misses nights and weekends
— which is exactly where H3 and H4 live. Systematic gaps are far worse than
random ones.

Options, best first:
1. **Old laptop + Docker.** `docker compose run --rm verify` then
   `docker compose up -d`. `restart: unless-stopped` survives host reboots.
2. **A $5 VPS.** Same three commands.
3. **Current laptop, plugged in**, lid-close set to "Do nothing".

**Overlapping captures merge cleanly** — dedup keys on `(vehicle_id,
vehicle_ts)`, the bus's own report, not the poll. Re-verified 2026-08-10 against
the *real* archive, not just the synthetic fixture: 19,910 raw rows from two
overlapping hosts collapse to the same 6,750 observations one host produces, and
the same holds for trip_updates (168,562) and service_alerts (522). So run both
across a handover and lose nothing.

**But migration is not a plain copy of `data/`.** Compaction drops `fetched_at`,
so compacted files can never be deduped against each other — compacting on both
machines and merging the outputs duplicates every row exactly, silently. The
runner compacts daily, so this is the default path if both hosts run over a day.
Copy the raw `dt=*/` files only, then recompact on the merged host. Full
procedure, including the filename collision on compacted day files, is in
[`docs/migration.md`](migration.md).

Unplugged-tonight settings (accepting battery death in a few hours):

```powershell
powercfg /change standby-timeout-dc 0
powercfg /change hibernate-timeout-dc 0
powercfg /setdcvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setactive SCHEME_CURRENT
```

Undo later: `powercfg /change standby-timeout-dc 15` and `LIDACTION 1`.

### H2 result — run 2026-08-10 against `gtfs-20260809T011916Z`

**214,917 annual bus-hours** recoverable, on a 12 mph target for segments ≥0.10
mi — 10.9% of the 1.98M scheduled bus-hours on those segments. Systemwide
trip-weighted scheduled speed is 14.4 mph.

The magnitude is dominated by one judgment call, the minimum segment length,
and the module now prints this table rather than a single number:

| min segment | 10 mph | 12 mph | 14 mph |
|---|---|---|---|
| 0.02 mi | 186,626 | 362,203 | 550,619 |
| 0.05 mi | 185,196 | 359,479 | 546,642 |
| **0.10 mi** | 105,275 | **214,917** | 338,913 |
| 0.25 mi | 11,089 | 22,206 | 37,595 |

0.02 mi is the GPS-noise floor, not a treatability floor: it credits savings on
300 ft hops whose runtime is signal cycle and dwell, where "bring it up to 12
mph" is not an achievable intervention. 0.25 mi is too strict in the other
direction — Philadelphia stop spacing is ~0.1 mi, so it discards Center City,
which is where the slowness actually is. Hence 0.10 mi as the headline. **Cite
the range, not the point estimate**; a single number here is the same
over-claiming the project accuses the study of.

Top corridors are Center City surface routes — 23, 33, 21, 42, 52 — at 3.5–5.9
mph scheduled. That is the classic bus-lane and signal-priority case, and it
survives the filters, which the previous top-20 (five slots taken by the NHSL
rail shuttle) did not.

**Not yet in dollars.** Needs the NTD cost per revenue hour (agency 3019). For
scale: matching SEPTA's claimed $27–30M savings requires $126–140 per revenue
hour. If the true NTD figure is above that, speed treatment beats the redesign's
own number on the redesign's own terms — but fetch the figure before claiming it.

### H8 — first field observation, 2026-08-11

A rider counted every seat taken and 12 standing on route 9 southbound out of
Ridge Av & Domino Ln at 07:45. That resolves to weekday trip `815913`, stop 10
of 56, with 55 minutes still to run. SEPTA's Phase 1 page names route 9 as the
rider alternative for **both** discontinued routes 35 and 62, so this is a
count taken on the receiving route, at the stop in question, 12 days before the
change. Written up in [`observations/README.md`](observations/README.md).

Two things came out of checking it, both of which change how H8 has to be run:

1. **The feed published no occupancy for that trip.** Vehicle 3422 reported
   nothing all morning while the other seven route 9 vehicles reported normally
   and none of them showed crowding. Taken at face value the data says route 9
   had no crowded AM trip that day. The general measurement is in
   `analysis/occupancy.py` and `docs/occupancy-coverage.md`.
2. **`peak_supply()` overstated capacity 5.1x.** It pooled weekday, Saturday and
   Sunday timetables and both directions across the whole route length. Route 9
   read as 36 trips and 990 seats per peak hour; past its busiest stop, weekday
   southbound, it is 7 trips and 192 seats. The error ran one way — toward
   concluding a receiving route has room. Fixed; capacity is now measured at the
   max load point in the peak direction on one service kind.

**The open question is persistence.** If vehicle 3422 works that block most
days, the 07:45 Domino departure is *systematically* unmeasured, which is a much
stronger claim than one dark morning. It needs several days of archive keyed on
`(trip_id, vehicle_id)` — the laptop archive can answer it and nothing else can.

### Runnable right now

```powershell
# H2 — the first real number the project produces
python -m analysis.speed --gtfs (Get-ChildItem data\raw\gtfs_static\*.zip | Select -Last 1).FullName --target-mph 12

# H7 overlap — needs no data at all
python -m analysis.recovery

# H8 — how much of the fleet the occupancy field actually covers
python -m scripts.capture_peak --out data\derived\peak.csv --until 09:45
python -m analysis.occupancy --capture data\derived\peak.csv --route 9

# Network structure
python -m analysis.graph --gtfs (Get-ChildItem data\raw\gtfs_static\*.zip | Select -Last 1).FullName

# Real compaction ratio — only meaningful once a full day has closed
python -m ingest.compact --dry-run
```

### Data still to fetch

- **NTD cost per revenue hour** — <https://www.transit.dot.gov/ntd/ntd-data>,
  agency 3019. Turns H2's bus-hours into dollars comparable to SEPTA's claimed
  $27–30M.
- **Stop-level ridership** —
  <https://opendataphilly.org/datasets/septa-ridership-statistics/>. Unlocks H1
  and the H7 recovery test. Note the gaps: no bus data for Fall 2020
  (ransomware), and mixed methodologies across years.
- **Census ACS + LEHD LODES** for H6 block groups. Free API key.
- **Transitland** for historical GTFS (`f-dr4-septa~bus`, 97 versions).

### RTKL request — filed status: NOT SENT

The single highest-leverage action available. Form is filled and verified page
by page; the PDF was delivered to the user in chat.

- Send to **openrecordsofficer@septa.org**, Attn: C. Neil Petersen, Esq.
- User must add: full name, mailing address, city, state, zip, phone, and
  **tick the affirmation checkbox** (an attestation of identity and residency —
  cannot be completed on their behalf; leaving it unchecked can get the request
  denied and any appeal dismissed).
- Item 3 is the one that matters: any record stating a cost-neutrality or
  revenue-hour constraint. That converts the project's central claim from
  inference into a document.
- Full detail in `docs/rtkl-request.md`.

---

## 7. Things a local-access session can do that the previous one could not

- Run the analysis modules against the real feed and report actual numbers.
- Start, stop, and verify the archiver directly instead of asking for pastes.
- Set up Docker on the old laptop and migrate the archive.
- Download the ridership, NTD, and LODES data.
- Test `run_archiver.ps1` end-to-end (the `--once` path is proven; the loop,
  `powercfg` call, and daily maintenance have run once but only briefly).

The previous session's sandbox had no route to septa.org, github.io, or
transitapp.com, and no PowerShell — which is why two bugs reached the user. Be
suspicious of anything in this repo that has only ever seen synthetic data.

---

## 8. Repo layout

```
ingest/archive_rt.py       GTFS-RT -> partitioned parquet (the time-critical one)
ingest/archive_static.py   content-addressed GTFS snapshots
ingest/compact.py          ~12x lossless compaction; run after a day closes
analysis/speed.py          H2 + NTD dollar conversion
analysis/suppression.py    H1
analysis/unmet_demand.py   H6
analysis/recovery.py       H7
analysis/absorption.py     H8 capacity from the schedule
analysis/occupancy.py      H8 crowding measured, and what the feed cannot see
scripts/capture_peak.py    one-corridor, one-window capture (narrow archiver)
observations/              rider field notes, checked against the feed
analysis/graph.py          node/edge export, betweenness
scripts/run_archiver.ps1   Windows runner (verify, sleep, restart, daily maint)
scripts/run_archiver.sh    macOS/Linux equivalent
scripts/check_capture.py   is it working, and what is in the archive
scripts/watch_sources.py   deterministic source-change detection, no LLM
docs/rtkl-request.md       the records request + filing checklist
SOURCES.md                 data inventory with blunt verdicts
COUNCIL.md                 background automation architecture
```

148 tests, all synthetic-data based. `python -m pytest tests/ -q`.

`data/` is gitignored. `git pull` will not touch the archive; `git clean -xfd`
would delete it.
