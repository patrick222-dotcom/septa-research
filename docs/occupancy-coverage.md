# What the occupancy field can and cannot see

`occupancy_status` in SEPTA's GTFS-RT vehicle feed is the strongest instrument
this project has. It measures crowding directly, which turns H8's third
circularity — a full bus records *fewer* boardings, so crowding suppresses the
metric that would reveal it — from an argument into a measurement, before and
after the August 23 cutover.

Before leaning on it, it has to be established what share of service it covers
and whether the uncovered share is random. It is not, and this is what a rider's
count on route 9 turned up.

## The case that prompted this

On 2026-08-11 a rider boarded route 9 southbound at Ridge Av & Domino Ln at
07:45 — weekday trip `815913` — and counted every seat taken plus 12 people
standing, at stop 10 of a 56-stop run.

Vehicle 3422 was working that trip. It published no `occupancy_status` on any
report, all morning. The seven other route 9 vehicles in service reported
normally, and the worst any of them showed was `FEW_SEATS_AVAILABLE`.

So SEPTA's own real-time data, read at face value, says route 9 had no crowded
AM trip that day. The one trip with an independent count of a standing load is
the one the data does not cover. Details in
[`observations/README.md`](../observations/README.md).

## Measured

<!-- BEGIN MEASURED -->
A capture of every vehicle in the system, 08:21–08:39 on Tuesday
2026-08-11 (23,592 reports from 814 vehicles on
131 routes, polled every 20 seconds):

| | |
|---|---|
| reports carrying occupancy | 58.4% |
| vehicles that **always** report | 456 |
| vehicles that **never** report | 342 |
| vehicles that report **intermittently** | 0 |
| routes with no occupancy anywhere | 45 of 131 |

Reporting is all-or-nothing per bus. Not one vehicle in the fleet reported
occupancy on some messages and not others, and that holds at every observation
threshold — including the 630 vehicles seen at least 20 times, of which 374 always
reported, 256 never did, and 0 did so intermittently.

Routes carrying no occupancy at all: 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 117, 118, 119, 120, 123, 124, 125, 126, 128, 130, 133, 204, 310, 59, 62, 66, 92, 93, 94, 98, BLVDDIR, D1, D2, LUCYGO, LUCYGR, M1, T1, T2, T3, T4, T5, WTR_BUS.

Coverage on the routes this project turns on:

| route | trips seen | dark trips | trip coverage |
|---|---|---|---|
| 35 | 1 | 0 | 100% |
| 47M | — | — | not in service during the window |
| 62 | 1 | 1 | 0% |
| 78 | — | — | not in service during the window |
| 80 | — | — | not in service during the window |
| 89 | 5 | 1 | 80% |
| 106 | 2 | 2 | 0% |
| 9 | 8 | 1 | 88% |
| 27 | 14 | 1 | 93% |
| 61 | 11 | 7 | 36% |
| 32 | 10 | 3 | 70% |
| 65 | 12 | 0 | 100% |

And route 9 itself, on the morning of the field note: **7 of 8 trips
reported**, 0 of them reaching standing room or worse. The unreported one
is `815913` — the trip with the rider count.
<!-- END MEASURED -->

## What follows from it

**The gap is per-vehicle, not per-message.** No bus reports intermittently, so
this is not a transmission problem that averaging over enough polls will smooth
out. It is a fixed property of the individual bus, which means it follows
vehicle assignment: which runs are covered on a given day is decided by the
depot, not by anything in the data.

**It is not predictable from the fleet number.** Equipped and unequipped buses
are interleaved through nearly every vehicle-number series in the city fleet, so
there is no "the 3800s are instrumented" rule to correct with. Only whole
series operating suburban and contracted service are uniformly dark. Per-route
coverage therefore ranges from 0% to 100% and is not stable.

**Count dark trips, not dark rows.** A chatty instrumented bus emits reports
every 20 seconds and will paper over a silent one in any row-weighted average.
The unit of the loss is a bus-load of riders, so `analysis/occupancy.py` reports
coverage at trip level and excludes unreported trips from the crowding rate
rather than counting them as uncrowded. That distinction is the difference
between "no crowded trips on route 9 this morning" and "no crowded trips among
the seven route 9 buses that were instrumented this morning."

**Two Phase-1 routes cannot be measured this way at all.** Routes 62 and 106
carried no occupancy in the capture, so for them the before/after crowding
comparison has to fall back on the schedule-and-boardings inference in
`analysis/absorption.py`. Both are low-service routes where that inference is
weakest.

**And the corridor's designated replacement is its least instrumented route.**
SEPTA's plan reallocates route 35's service to route 61, extended along Umbria
St, Domino Ln and Ridge Ave. Route 61 had the lowest trip coverage of any route
in the Roxborough corridor in this capture — worse than the 9, the 27, the 32 or
the 65. If the question after August 23 is whether the extended 61 is carrying
the riders it was supposed to carry, and whether it is full when it does, the
occupancy field will answer it for a minority of its trips.

## How to redo it

```bash
python -m scripts.capture_peak --out data/derived/peak.csv --until 09:45
python -m analysis.occupancy --capture data/derived/peak.csv --route 9
```

Or against the archive, which is the version that matters once it spans the
cutover:

```bash
python -m analysis.occupancy --archive data/raw/rt/vehicle_positions
```

## Caveats, and the one thing that would sharpen this

This is a single weekday morning in one city. Two limits are worth stating
before anyone quotes it:

- **One window.** Coverage percentages are what was observed in this capture,
  not an agency statistic. Rerun across several days before citing a number.
- **All-or-nothing is inferred from a short observation.** A bus seen for
  fifteen minutes that never reported is very likely unequipped, but "never" is
  a claim about the window. It holds across every vehicle with enough reports to
  judge, and no vehicle anywhere in the capture reported intermittently, which is
  what makes the equipment reading the natural one.

**The sharper claim needs the archive.** If vehicle 3422 works the same block
most weekdays, then the 07:45 departure from Ridge & Domino is not
*occasionally* unmeasured — it is systematically unmeasured, and the crowding
on the corridor's fullest scheduled trip never enters SEPTA's data at all. That
is a much stronger statement, and answering it needs several days of archive
keyed on `(trip_id, vehicle_id)`. Nothing but the running archive can answer it,
and it cannot be answered retroactively after August 23.
