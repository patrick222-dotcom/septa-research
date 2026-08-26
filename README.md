# SEPTA bus network: an independent gap analysis

> **Picking this up fresh? Read [`HANDOFF.md`](HANDOFF.md) first.** It has the
> current machine state, what has been verified against real data versus only
> synthetic, the two bugs that real hardware exposed, and the prioritised next
> actions.


A data project to test whether SEPTA's New Bus Network (formerly "Bus
Revolution") solves the problems its riders actually have — built bottom-up
from open data rather than from the study's own framing.

## Start here: sharpen the thesis before you build anything

The starting intuition was that SEPTA's consultants are *biased in how they
retrieve and frame data to confirm a hypothesis*. That is directionally right
but aimed at the wrong target, and if you lead with it you will lose the
argument on the first counterpunch:

- The consultant (Nelson\Nygaard) ran a conventional, defensible market
  analysis. There is no obvious data malpractice to find.
- SEPTA moved to Swiftly for AVL/APC data, so the inputs are *better* than the
  manual counts they replaced, not cherry-picked.
- **TransitCenter — an independent, rider-side, pro-transit outfit — ran their
  own equity analysis in 2024 and concluded the plan preserves or improves
  access for most riders.** If your pitch is "the data was rigged," that study
  is the rebuttal, and it comes from your own side of the table.

The defensible version of your intuition is not about data collection. It is
about **scope**:

> The study is not biased in how it gathered data. It is constrained in what it
> was allowed to consider, and those constraints determined the answer before
> any data was collected.

Three constraints did the work:

1. **Cost-neutrality.** The redesign was required to be revenue-hour neutral.
   A study that cannot spend money can only ever recommend *moving service from
   one place to another*. Every problem whose solution costs money is
   invisible to it by construction — not suppressed, just out of frame. This
   is why the output is a map of rerouted lines rather than a program of bus
   lanes, signal priority, and all-door boarding.

2. **Boardings as the objective.** Ridership-maximization optimizes observed
   boardings. Boardings cannot distinguish "few people want to travel here"
   from "the service is too infrequent and unreliable to use." The model
   resolves that ambiguity against the worst-served places — and then cutting
   them makes the prediction come true. See `analysis/suppression.py`.

3. **Speed treated as exogenous.** The network was redrawn on top of fixed
   running speeds. But speed is a policy variable, and it is the *only* lever
   that produces service for free: a faster bus completes more trips per
   bus-hour, which is frequency at no additional operating cost. A study bound
   by cost-neutrality should have made speed its central finding. It did not.
   See `analysis/speed.py`.

Lance Haver's critique — that rearranging routes does nothing about
reliability, operator shortages, or parking-clogged streets — is the same
observation from the rider's side. It is the strongest existing public
criticism and your analysis should quantify it rather than repeat it.

There is also a fourth problem the original study could not have anticipated,
and it may be the strongest argument available to you:

4. **The baseline moved out from under the plan.** The network was designed on
   2021–2023 travel patterns and approved in May 2024. Then the 2025 funding
   crisis hit: a $213M deficit, ~20% service cuts enacted, fares up 21.5%, and
   dozens of routes eliminated. Phase 1 was implemented on 2026-08-23/24 — on a
   demand surface that has been substantially reshaped since the design was
   fixed.
   Whether the plan is still optimal for the city that exists now is an
   empirical question nobody has publicly asked. **Verify the current funding
   and service status before building on this** — it moved fast and reporting
   from 2025 may be stale.

Framed this way you are not accusing anyone of bad faith. You are saying: the
study answered the question it was scoped to answer, and that was the wrong
question. That is both harder to rebut and more damaging.

---

## Phase 1 has landed — the pre-period is closed

**Phase 1 of the New Bus Network took effect on 2026-08-23 and 2026-08-24.**
Routes 35, 47M, 62, 78, 80, 89 and 106 are gone; routes 72 and 76 are new; six
routes were extended and nineteen more were changed. Whatever the archive holds
as of 2026-08-22 is the entire "before" sample, and it cannot be extended.

Read [`docs/phase1-cutover.md`](docs/phase1-cutover.md) before analysing
anything across the cutover. Three findings there change the design: the change
landed on **two dates**, not one; **19 non-eliminated routes were also treated**,
so the control group is not "everything else"; and the **M is running as a
substitute bus** through 2026-12-19, contaminating bus-side statistics across
the whole window. The structured record is
[`data/phase1_changes.json`](data/phase1_changes.json).

Keep the archiver running — the post-period is being collected now, and it is
just as non-reproducible as the pre-period was.

```bash
pip install -r requirements.txt
python -m ingest.archive_rt --once          # smoke test one poll
python -m ingest.archive_rt                 # then leave it running
```

Run it somewhere that stays up (a $5 VPS, a Raspberry Pi, a cron-restarted
systemd unit). Roughly 50–200 MB/day compressed. If you get a clean
before/after on even a few of those routes, you will have a dataset no
consultant and no advocacy group has, and your proposal stops being an opinion
and starts being evidence.

The schedule side is perishable too. `gtfs_public.zip` serves only the
*current* feed, and `septadev/GTFS` is a changelog, not a data store — it has
never contained GTFS files (verified across all 269 commits). Historical
versions come from [Transitland](https://www.transit.land/feeds/f-dr4-septa~bus)
(97 archived versions, free non-commercial API key), but do not rely on a third
party's archive having no gap at exactly the cutover you care about. The
archiver snapshots the static zip alongside the real-time feed for that reason —
a few MB per version buys independence.

---

## The six testable hypotheses

| # | Hypothesis | Data | Status |
|---|-----------|------|--------|
| H1 | Low-ridership routes reflect suppressed demand, not absent demand | stop ridership + ACS + LODES + GTFS | `analysis/suppression.py` |
| H2 | Speed improvements free more service than the redesign reallocates | GTFS static, then RT archive | `analysis/speed.py` |
| H3 | Transfer-dependent redesign penalizes off-peak riders, hidden by peak-hour averages | GTFS + r5/OTP isochrones | not built |
| H4 | The network is calibrated to peak commutes; transit-dependent riders work off-peak shifts | LODES sector/wage + GTFS span | not built |
| H5 | The 2025 shock invalidated the design baseline | ridership 2019 vs 2023 vs 2025 | not built |
| H6 | Transit is uncompetitive with driving for the trips people most need | gravity OD + GTFS + car times | `analysis/unmet_demand.py` |
| H7 | The routes called low-ridership were eliminated for months first, so the evidence is circular | 2025 cut list + stop ridership | `analysis/recovery.py` |
| H8 | Receiving routes cannot absorb displaced riders at peak, and crowding suppresses the metric that would show it | GTFS + stop ridership + RT occupancy | `analysis/absorption.py` |

**H2 is the one to lead with.** It produces a single number — annual bus-hours
recoverable from speed treatment — that sits directly next to the redesign's
own claimed $27–30M in savings. If it is larger, and it very likely is, the
whole framing of the project is on the record as having optimized the smaller
lever. It also runs today on GTFS static alone, no archive required.

**H3 is where the equity argument actually lives.** TransitCenter found neutral
outcomes *on average, at peak*. Averages are where this kind of harm hides.
Run the same access-to-jobs isochrones at 5am and 11pm, disaggregate to block
groups, and weight by zero-car households. A grid-and-transfer network degrades
badly when frequency drops, because the transfer penalty scales with headway —
so any harm concentrates in exactly the off-peak hours the headline analysis
did not report. That is a specific, checkable claim.

**H6 escapes SEPTA's measurement universe entirely.** Everything above still
works inside data that only sees trips that happened *on a bus*. A trip made by
car, or not made at all because the bus would have taken 70 minutes, leaves no
trace in boardings, APC counts, or farebox — SEPTA is structurally blind to its
own non-customers.

The tempting fix is trip-planner search data. It is not obtainable: nobody
publishes query logs, Google Trends is metro-level and useless at route scale,
and scraping Maps violates the ToS (see `SOURCES.md`). So instead of *sampling*
intent, `unmet_demand.py` **generates** it — a gravity model enumerates the
trips a city this shape should produce, then prices each one by transit and by
car. Where that ratio exceeds ~2, anyone with a car drives; above ~3 transit
isn't a real option. Weight by zero-car households and you have a ranked map of
trips people must be making somehow that transit is failing.

That's better than query data for this purpose: complete rather than sampled,
no ToS exposure, and it prices the counterfactual a boardings-based model
cannot compute.

---

## What is built

```
config.py                  paths, endpoints, NBN phase route lists
ingest/archive_rt.py       GTFS-RT -> parquet archiver (RUN THIS NOW)
analysis/speed.py          H2: segment speeds + bus-hour recovery scenario
analysis/suppression.py    H1: latent-demand index
analysis/graph.py          node/edge export + structural centrality
analysis/recovery.py       H7: 2025-cut vs NBN overlap + recovery test
analysis/absorption.py     H8: receiving-route capacity and crowding risk
analysis/unmet_demand.py   H6: transit-vs-car competitiveness surface
tests/                     synthetic-data validation, 131 tests
scripts/watch_sources.py   deterministic source change detection (no LLM)
SOURCES.md                 dataset inventory with URLs and gotchas
COUNCIL.md                 background automation architecture
```

```bash
python -m pytest tests/ -q                        # 131 passed
python -m analysis.speed --gtfs data/raw/gtfs_static --target-mph 12
```

The tests use synthetic data with planted ground truth, so the arithmetic is
verifiable without waiting on downloads. One of them
(`test_fitting_on_all_stops_destroys_the_signal`) encodes the central
methodological claim of H1 as an assertion: fit the demand model on all stops
instead of well-served ones and the signal measurably degrades.

**Nothing here has been run against real SEPTA data yet.** It was developed in
a sandbox with no network access to septa.org, so every endpoint URL in
`config.py` is from documentation, not from a successful request. Expect to fix
at least one URL on first run.

## Honest limitations

- **Scheduled speed is not observed speed.** H2 on GTFS static is a *lower
  bound*; schedules already absorb congestion as padding. The gap between
  scheduled and observed (once you have RT archives) is itself a finding — it
  measures how much slack SEPTA baked in to hide unreliability.
- **The suppression index is a screening tool, not a forecast.** It produces a
  ranked list of places where "low ridership" deserves scrutiny. Each candidate
  needs a human look at *why* service is thin.
- **Cost-neutrality is a real constraint, not a strawman.** SEPTA genuinely
  cannot spend money it does not have. The argument is not "they should have
  ignored the budget" — it is that speed treatment is the lever that produces
  service *within* the constraint, and it was scoped out anyway.
- **You are one person against a multi-year consultant study.** Pick the
  narrowest defensible claim (H2), prove it cleanly, and publish that. A tight
  argument about one lever beats a sprawling critique of everything.

See `SOURCES.md` for the data inventory.

---

## Running the archiver on a laptop tonight

**Docker (recommended — a spare machine, and you stop thinking about it):**

```bash
git clone https://github.com/patrick222-dotcom/septa-research.git
cd septa-research

docker compose run --rm verify     # DO THIS FIRST — fails if the feed writes nothing
docker compose up -d               # start
docker compose logs -f archiver    # watch
```

Best option if you have hardware to spare. `restart: unless-stopped` survives
crashes *and* host reboots, which no shell loop does. Sleep, lid-close, and
PowerShell execution policy all stop being your problem. Data lands in `./data`
on the host, so the container is disposable.

The healthcheck deliberately does not ask "is the process alive" — a poller that
has silently stopped writing looks identical to a healthy one. It checks that a
parquet file was modified in the last 10 minutes:

```bash
docker compose ps          # STATUS shows (healthy) / (unhealthy)
```

Moving to a VPS later is the same three commands.

**Windows (PowerShell):**

```powershell
git clone https://github.com/patrick222-dotcom/septa-research.git
cd septa-research
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

powershell -ExecutionPolicy Bypass -File .\scripts\run_archiver.ps1 -Verify
powershell -ExecutionPolicy Bypass -File .\scripts\run_archiver.ps1
```

**macOS / Linux:**

```bash
git clone https://github.com/patrick222-dotcom/septa-research.git
cd septa-research
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

./scripts/run_archiver.sh --verify   # confirm the feed works (30 seconds)
./scripts/run_archiver.sh            # then leave it running
```

The script verifies the feed writes real parquet before committing to an
overnight run, keeps the machine awake (`caffeinate` on macOS,
`systemd-inhibit` on Linux), and restarts the archiver if it crashes.

**Stay plugged in, and mind the lid.** On macOS, closing the lid on battery
sleeps regardless of `caffeinate`. On Windows, `SetThreadExecutionState` blocks
*idle* sleep but does not override the lid-close action at all — set lid-close to
"Do nothing" while plugged in, or leave the lid open.

**Do not put the repo in OneDrive/Dropbox/iCloud.** This bites hardest on
Windows, where Documents lives in OneDrive by default and Files On-Demand can
evict local copies with no error. Sync churn on thousands of
small parquet files can corrupt or evict them, and this archive cannot be
re-collected. Keep it local and sync a batched snapshot later — the script
warns if it detects a synced folder.

In the morning:

```bash
find data/raw/rt -name '*.parquet' | wc -l   # expect thousands
du -sh data/raw/rt
```

---

## Storage

Raw polling writes ~590 MB/day. `ingest/compact.py` reduces that ~12x, losslessly:

```bash
python -m ingest.compact --dry-run        # measure first
python -m ingest.compact                  # write compacted daily files
python -m ingest.compact --delete-source  # reclaim, only after verifying
```

| | raw | compacted |
|---|---|---|
| per day | ~590 MB | ~49 MB |
| per year | ~214 GB | ~18 GB |

Measured on a simulated peak hour (1,200 buses, 20s polls, buses reporting every
30s, predictions revised every ~5 min). Real feeds are messier, so treat 12x as
an estimate, not a guarantee — run `--dry-run` on your own data.

The saving is **not** a clever encoding. Parquet already does dictionary, run-length
and delta encoding when dtypes allow. It comes from three things:

1. **File count.** 4,320 tiny files per feed per day; parquet footers and column
   statistics dominate at that size and compression never amortises.
2. **Repeat rows.** Buses report every ~30s while we poll every 20s, and trip
   updates re-send unchanged predictions on every poll. Repeats collapse into one
   row carrying `first_seen`/`last_seen`/`poll_count`, so "this observation was
   current from T1 to T2" is preserved rather than stored N times.
3. **Wide dtypes.** float64 for coordinates that are float32 at the source, and
   object strings for route ids drawn from ~130 values.

Run it nightly. Default is non-destructive; `--delete-source` only removes the
per-poll files after reading the compacted file back and checking the row count.

### Starting now and moving later

Do not wait for the ideal host. Every day of pre-period is doing real
inferential work (parallel trends), and the archive is just files — migrating is
a directory copy:

```bash
docker compose down                 # or Ctrl-C the script
# copy ./data to the new machine, then start there
```

Compact first and it is ~49 MB/day instead of ~590.

**Running on two machines at once is safe**, and worth doing across a migration
so there is no gap at the handover. Merge the two `data/raw/rt/` trees — same
`dt=` directories, filenames differ — and run `python -m ingest.compact`.
Deduplication is on `(vehicle_id, vehicle_ts)`, the identity of the *bus's own
report*, not of your poll, so overlapping captures collapse to the correct union.
Verified: 24 raw rows from two overlapping machines compact to the 12 real
observations, no duplicates and no gaps.

The same property makes a brief outage on one machine harmless if the other was
running.
