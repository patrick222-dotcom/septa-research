# Phase 1 landed: 2026-08-23 and 2026-08-24

Source of record: SEPTA's ["New Bus and Metro Schedules"](https://wwww.septa.org/news/bus-metro-schedules/)
post (WP post 38848, published 2026-08-24 14:19 UTC, last modified 2026-08-24
19:04 UTC) and the [New Bus Network – Phase 1](https://wwww.septa.org/initiatives/bus/phase-one/)
page. Retrieved 2026-08-26. The structured extract is
[`data/phase1_changes.json`](../data/phase1_changes.json).

**The pre-period is closed.** The deadline this repo was built around has
passed. Whatever the archive holds as of 2026-08-22 is the entire "before"
sample for Phase 1; it cannot be extended. Everything from here is the "after"
side and the analysis it supports.

---

## What actually changed

SEPTA's own headline: *"two new routes and six extensions. Seven existing routes
were eliminated,"* plus frequency, realignment and efficiency changes. The
change table bears that out exactly — 2 new, 6 extended, 7 discontinued — across
**26 listed routes**, which is the first thing that matters here.

| Change | Routes |
|---|---|
| Discontinued | 35, 47M, 62, 78, 80, 89, 106 |
| New | 72 (Frankford TC ↔ Cedarbrook Plaza), 76 (Columbus Commons ↔ Olney-Rising Sun Loop) |
| Extended | 45, 53, 60, 61, 79, 105 |
| Realigned | 25, 49, 57, 64, 105 |
| Shortened / segment dropped | 17, 25, 44, 49, 52, 53, 57, 60, 64, 73 |
| Trips increased | 25, 39 (Sat evening only), 60, 64, 105 |
| Trips reduced | 4, 32, 39 (weekday), 44 |

The seven eliminations are exactly `NBN_PHASES["2026-08"]` in `config.py`, which
means the list this repo has been working from was right. Nothing else about the
phase was in the repo, and the rest is what changes the design.

### Two cutover dates, not one

The majority of changes took effect **Sunday, August 23**. The Route 105
extension and the Route 106 elimination took effect **Monday, August 24**.

Route 106 therefore has one additional day of pre-period, and a single
system-wide cutover timestamp mislabels it. Use the per-route `effective` field
in the JSON rather than a constant.

### The control group is not "everything else"

This is the finding with the most consequence for the natural experiment. The
design needs untreated comparison routes, and the obvious move — "any route not
in the elimination list" — is wrong in two ways:

1. **19 non-eliminated routes were changed.** Trip counts fell on 4, 32, 39 and
   44 and rose on 25, 60, 64 and 105. A route whose service level moved is not a
   control; it is a second treatment.
2. **SEPTA says the table is not exhaustive:** *"As with any normal schedule
   change, there will also be minor adjustments to times and frequency on a few
   routes not listed here."* So the table is a floor on contamination, not a
   census of it. Control status has to be established from a GTFS static diff
   across the cutover, with this table as the known-treated set, not asserted
   from the table alone.

---

## SEPTA's stated alternatives — now a testable claim

`analysis/absorption.py` derives receiving routes from geometry and says
explicitly that it "does not assume SEPTA's stated diversion paths." Those
stated paths now exist in writing, per eliminated route:

| Eliminated | SEPTA's named alternatives |
|---|---|
| 35 | 9, 27, 61 |
| 47M | 47 |
| 62 | 9, 27, 61, Manayunk/Norristown Line |
| 78 | **none given** |
| 80 | 22, 51, 55, 72, 310 |
| 89 | L (Market-Frankford Line), 3, 25, 53, 76 |
| 106 | M (Norristown High Speed Line), 31, 65, 103, 105, Paoli/Thorndale Line |

That turns absorption from an inference into a comparison: geometry-derived
receivers versus the ones SEPTA named, and then whether the named ones have the
headroom. Three specifics are worth stating before any computation:

- **Route 78 is offered no alternative at all.** Every other elimination names
  something. At two trips per week, 78 is a husk (see `HANDOFF.md`), so this is
  small in riders — but it is SEPTA's own record that the service was not
  replaced.
- **Two eliminations are backfilled by Regional Rail** (62 → Manayunk/Norristown
  Line, 106 → Paoli/Thorndale Line). Regional Rail is a different fare product.
  "There is an alternative" and "there is an alternative at the same price" are
  not the same claim, and the distinction is invisible to a coverage analysis.
- **Route 89's alternatives include two routes that did not exist before this
  phase** (76) or were themselves shortened in it (25 — shortened to Frankford
  TC ↔ Spring Garden). The receiving network is itself under treatment, so
  "before" capacity on the receivers is not the capacity riders were moved into.

Route 80's alternative list has the same property: it names the brand-new Route
72.

---

## Confound: the M is a bus right now

The M (Norristown High Speed Line) is replaced by shuttle buses for the
Bridgeport Viaduct rehabilitation:

| Window | Substituted segment |
|---|---|
| Aug 1 – Aug 30, 2026 | Norristown TC ↔ Gulph Mills |
| Aug 31 – Dec 19, 2026 | Norristown TC ↔ Bridgeport |
| Jan 18 – Feb 6, 2027 | third and final outage |

This window covers the Phase 1 cutover completely — the whole pre-period and
roughly four months of post-period. Rail-substitution buses show up in the bus
real-time feed, running on streets with no scheduled bus service, at speeds set
by a rail replacement rather than by traffic. Commit `f34e8d2` already corrected
an H2 estimate that had been inflated by this class of vehicle; this is the
specific instance that spans the natural experiment, and any bus-side statistic
crossing Aug 2026 – Dec 2026 has to exclude it.

It also lands on the substance: SEPTA names the M as an alternative for
discontinued Route 106, while the M is itself a shuttle bus through December 19.

> **Source discrepancy.** The schedules post says the shuttle runs "for 20
> consecutive weeks through December **2027**." The M shuttle post gives Aug 1 –
> Dec 19, **2026** for this phase, with the final outage in early 2027. Twenty
> weeks from Aug 1 2026 ends in mid-December 2026, so the 2027 in the schedules
> post is an error on SEPTA's page. `data/phase1_changes.json` records both.

---

## Reading SEPTA's site programmatically

`www.septa.org` is an Angular single-page app. **Every path under it returns the
same 9,865 bytes with the same `ETag`** — the homepage, the bus initiative page
and the schedules post are byte-identical. The readable content is served by the
WordPress origin at `wwww.septa.org` (four w's; this is SEPTA's own
`septaWPUrl`, not a typo), and `https://wwww.septa.org/wp-json/wp/v2/posts` is
public.

This had already broken something. `scripts/watch_sources.py` watched
`https://www.septa.org/initiatives/bus/` for "the plan itself changed — new
phase dates, revised routes, withdrawn segments." Because that URL's `ETag` is
the SPA build's, the watcher could only ever fire on a front-end redeploy. Phase
1 was announced, hearing-approved and implemented without it being able to
notice. Fixed in this change: the source now points at the WordPress origin, and
a second source watches the schedules post through the REST API.

One wrinkle: Cloudflare rewrites email addresses in the WordPress HTML with a
per-response random key, so raw body hashes churn on every fetch. `Source.strip`
removes those tokens before hashing — verified stable across repeated fetches.

---

## Post-cutover route roster

`data/phase1_changes.json` also carries every route SEPTA published a new
schedule PDF for, grouped by effective date: **92 routes on Aug 23** (city bus,
BLVDDIR, and Metro K, L, B, T1–T5, G) and **61 on Aug 24** (suburban, LUCY, D1,
D2). All seven eliminated routes are absent from both lists.

This is a useful independent check on the GTFS feed: if a route has a published
schedule and no trips in the feed — or the reverse — one of the two is wrong.

---

## What this changes for the analysis

1. Stop treating the cutover as future. It is 2026-08-23/24, per route.
2. Build the control set from a GTFS static diff across the cutover, treating
   the 26 routes in this table as known-treated and assuming nothing about the
   rest.
3. Exclude M substitution buses from every bus-side statistic spanning
   Aug – Dec 2026.
4. Run `analysis/absorption.py` twice — geometry-derived receivers, and SEPTA's
   named alternatives — and report the gap between them.
5. Check the pre-period the archive actually holds against 2026-08-22. Per
   `HANDOFF.md` the capture ran at 10.5% uptime with zero AM-peak coverage in
   its first 48 hours; whatever it recovered to, that number is now fixed and
   every claim of a before/after effect has to be sized against it.
