# Field notes

Rider observations, and what the feed said about the same bus.

A single anecdote proves nothing about a network. What it does is name a
specific bus at a specific minute, and that is a testable claim — the vehicle
feed either corroborates it or it does not. When it does not, the anecdote has
found something about the *data*, which is worth more than another data point
about the corridor.

`field_notes.csv` is the log. Each entry needs the route, direction, stop, and
the time you boarded, because those four things resolve to exactly one trip in
GTFS. Count standees if you can; "crowded" is not a measurement and will not
survive contact with anyone defending the plan.

To check an entry:

```bash
# which scheduled trip was it
python -m analysis.occupancy --capture data/derived/peak_20260811.csv --route 9

# what the corridor's capacity actually is at that stop
python -m analysis.absorption --gtfs data/raw/gtfs_static/gtfs_public.zip --peak 7-9
```

---

## 2026-08-11 — route 9 southbound, Ridge Av & Domino Ln, 07:45

**Observed.** Every seat taken and 12 people standing, boarding southbound at
Ridge Av & Domino Ln at 07:45 on a Tuesday.

**The trip.** Weekday trip `815913`, scheduled out of stop 907 (Ridge Av &
Domino Ln - FS) at 07:45:48 for 4th & Walnut. It is **stop 10 of 56** — the bus
is six minutes and 47 seconds into a 62-minute run, with 55 minutes of Ridge
Avenue, East Falls and Center City still ahead of it. Whatever the load was at
Domino, it was not the trip's maximum.

**What the feed said.** Nothing. Vehicle 3422 was tracked through the whole
window and published no `occupancy_status` on a single report. The other seven
route 9 vehicles in service that morning all reported, and the worst any of
them showed was `FEW_SEATS_AVAILABLE`.

Read SEPTA's own real-time data for route 9's AM peak on 2026-08-11 and it says
there was no crowded trip. The one trip a rider counted twelve standees on is
the one the data does not cover.

### Why that bus was full

Not because the corridor is unusually busy — because of where it sat in the
headway. Scheduled southbound departures from Ridge & Domino:

| departure | gap |
|---|---|
| 07:00:48 | 15 min |
| 07:08:48 | 8 min |
| 07:23:48 | 15 min |
| **07:45:48** | **22 min** |
| 08:03:48 | 18 min |
| 08:26:48 | 23 min |
| 08:50:48 | 24 min |

The 07:45 follows the longest gap of the morning. A bus that collects 22 minutes
of arrivals on a corridor otherwise running every 8–15 carries roughly half
again what its neighbours carry, and it does so as a matter of timetable, not
demand. This is a scheduling artefact that produces a crowding experience, and
it is invisible to any metric averaged over the peak.

### Why it matters for the redesign

SEPTA's Phase 1 page, on discontinuing route 35 (August 23–24, 2026):

> Route 35 will be discontinued. Service will be allocated to Route 61, which
> will be extended along Umbria St, Domino Ln and Ridge Ave to Summit Loop.
> **Riders may also use Routes 9 and 27.**

and on route 62:

> Route 62 will be discontinued. Riders can use Routes **9**, 27 and 61 as
> alternatives.

`analysis/absorption.py` was written against the hypothetical version of this
sentence — "this is why 'riders can use the 9 instead' is not a finding, it is a
hypothesis about a bus that may already be leaving people at the curb." SEPTA
has now published the sentence, naming route 9 as the alternative for two
discontinued routes, and the first rider count taken on route 9 at the stop in
question shows a standing load at stop 10 of 56.

Route 27 is named too, but it is not at this stop. Its nearest stop to Ridge &
Domino is Henry Av & Wigard Av, **0.56 miles away** — more than twice the 0.25
mile threshold this project uses for "there is another bus nearby", and uphill.
What actually serves Ridge Av & Domino Ln toward Center City today is route 9,
and after August 23 it will be route 9 plus the extended 61.

### What this is not

One rider, one morning, one bus. It does not establish that route 9 is
systematically overcrowded, and it is not evidence about the average. It
establishes three narrower things, each of which is checkable:

1. A standing load with 12 standees occurred on trip 815913 on 2026-08-11.
2. SEPTA's real-time feed carried no occupancy for that trip, while carrying it
   for the seven others on the route that morning.
3. Therefore the occupancy field cannot be used on its own to establish that
   this corridor has room, in either direction — before or after the change.

The general version of (2) — how much of the fleet and which routes the
occupancy field covers — is measured in
[`docs/occupancy-coverage.md`](../docs/occupancy-coverage.md).
