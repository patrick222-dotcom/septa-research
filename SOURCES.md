# Data inventory

Everything needed for H1–H5 is public. Ranked by value-to-effort.

> Most URLs here were verified against documentation as of 2026-08, **not**
> against live requests — the development sandbox had no network route to
> septa.org. Treat those as a starting point. The exception is §10, added
> 2026-08-26: every URL in it was fetched live, and the four-w gotcha noted
> there was found that way.

---

## Tier 1 — the load-bearing datasets

### 1. SEPTA stop-level ridership  ← the crown jewel
- <https://opendataphilly.org/datasets/septa-ridership-statistics/>
- Also on data.gov under publisher SEPTA; CSV + GeoJSON via ArcGIS.
- **Average daily boardings *per stop*, fall 2014–present**, plus a Summer 2025
  bus stop summary.
- This is the only public dataset fine-grained enough to second-guess a
  route-level redesign. A route average hides the fact that three stops carry
  the route; stop-level data exposes it.
- **Gotchas** — these matter for H5:
  - **No bus data at all for Fall 2020** (ransomware attack).
  - Articulated buses and Boulevard Direct missing Aug 2020 – Feb 2022, same cause.
  - Weekend bus data unreliable before 2017 (thin APC coverage).
  - Bus figures come from mixed methods by route and year; trolley is clean APC.
    Do not treat a 2015 bus number and a 2024 bus number as the same
    measurement. If you claim a trend, show you handled this.

### 2. SEPTA GTFS static — current feed, plus a third-party archive for history
- Current zip: <https://www3.septa.org/developer/gtfs_public.zip> (**current only** —
  fetching it tomorrow gets you tomorrow's network, not today's)
- Historical: **Transitland** <https://www.transit.land/feeds/f-dr4-septa~bus> —
  97 archived feed versions, Onestop ID `f-dr4-septa~bus`. Free Hobbyist/Academic
  plan for non-commercial use; download via the v2 REST `/feed_versions` endpoint.
- Changelog: <https://github.com/septadev/GTFS> — tells you *which* feed version
  was live on a given date, and what changed. Pair it with Transitland to pull
  the right version.

> **Correction.** An earlier version of this file claimed the `septadev/GTFS`
> repo is versioned GTFS data, so `git log` would reconstruct the network on any
> past date "free and retroactive." **That is wrong.** Across all 269 commits on
> `master`, the only file ever committed is `README.md` — the repo is a changelog
> and issue tracker, not a data store. Verified 2026-08-03 by cloning the full
> history and listing every path ever committed.
>
> Two consequences. Historical schedules cost an API key and a bit of work
> instead of being free. And **the current feed is perishable**: if Transitland's
> archive turns out to have a gap around the New Bus Network cutover, the
> pre-change schedule is gone the same way the real-time data would be. Snapshot
> `gtfs_public.zip` yourself alongside the RT archive — it is a few MB per
> version and it removes the dependency entirely.

### 3. SEPTA GTFS-RT — **live only, no history, archive today**
- `https://www3.septa.org/gtfsrt/septa-pa-us/Vehicle/rtVehiclePosition.pb`
- `https://www3.septa.org/gtfsrt/septa-pa-us/Trip/rtTripUpdates.pb`
- `https://www3.septa.org/gtfsrt/septa-pa-us/Service/rtServiceAlerts.pb` — **archive
  these too.** They are the confound log: a detour or street closure on a
  comparison route during the study window produces a speed change that has
  nothing to do with the redesign, and the vehicle feed cannot tell you which it
  was. Without them you explain anomalies after the fact instead of excluding them.
- JSON alternative (no protobuf): `https://www3.septa.org/api/TransitViewAll/index.php`
  — carries `late` in minutes; lower fidelity but far simpler.
- **Capture is system-wide, not route-filtered.** These feeds return every bus on
  every route; `archive_rt.py` stores all of it and filters only at analysis
  time. That is deliberate — you cannot retroactively widen a capture.
- Gives observed speed, actual headways, bunching, and schedule adherence:
  everything the scheduled-speed analysis can only bound.
- **Unrecoverable if not captured.** See `ingest/archive_rt.py`.

---

## Tier 2 — the demand side

### 4. Census ACS 5-year, block group
- `https://api.census.gov/data/2023/acs/acs5` (free key, generous limits)
- **B08201** household size × vehicles available → zero-car share. The single
  best proxy for transit dependence; someone with no car has no alternative
  when a route is cut, so this is what should weight any equity analysis.
- **B19013** median household income · **B03002** race/ethnicity (Title VI
  framing) · **B25003** tenure.

### 5. LEHD LODES (workplace jobs)
- `https://lehd.ces.census.gov/data/lodes/LODES8/pa/wac/pa_wac_S000_JT00_2022.csv.gz`
- Jobs by **workplace census block**, split by sector and wage tier.
- The wage split (CE01 ≤ $1,250/mo) is the key to H4: low-wage jobs concentrate
  in healthcare, food service, and warehousing — shifts that start at 5am and
  end at 11pm. A model calibrated on 9-to-5 commuting cannot see this demand,
  and the people working those shifts are disproportionately the ones without
  cars.
- RAC (residence) and OD (origin-destination) pairs are in the same tree; OD
  gives you actual commute flows to test against network geometry.

### 6. National Transit Database
- <https://www.transit.dot.gov/ntd/ntd-data>
- Monthly ridership, revenue hours, and **operating cost per revenue hour** by
  agency and mode.
- Needed to convert H2's bus-hours into dollars — that conversion is what makes
  the number comparable to SEPTA's claimed $27–30M savings. Also lets you
  benchmark SEPTA's cost per hour against peer agencies.

---

## Demand-side: what people actually want, not what SEPTA measured

Every Tier 1–2 source is supply-side. They observe trips **that happened on a
bus**. A trip made by car, or by Uber, or not made at all because the bus would
have taken 70 minutes, leaves no trace in any of them. SEPTA is structurally
blind to its own non-customers, and a ridership-maximizing model built on that
data optimizes for the riders it already has.

These are the sources that see the other side. Verdicts are blunt on purpose —
several popular suggestions are dead ends and are worth ruling out fast.

### ✅ DVRPC Household Travel Survey — the real prize
- <https://www.dvrpc.org/transportation/modeling/data/> · catalog: <https://catalog.dvrpc.org>
- The 2012–13 survey is public: **80,000+ trips**, origin and destination TAZ,
  mode, purpose, and time of day. These are trip *diaries* — every trip a
  household made, including the ones they drove.
- **The killer query: trips where both endpoints are near transit and the
  household still drove.** That is revealed transit failure, individually
  documented. It is exactly the "what do people actually want" signal, and it
  is better than search data because it captures completed intent *with the
  mode choice attached*.
- DVRPC and SJTPO **launched a new household travel survey in 2026** — in the
  field now. Worth contacting them; regional planning commissions are usually
  glad to talk to a serious independent analyst, and being known to them before
  you publish is worth more than the data.

### ✅ Indego bikeshare trip data — open, trip-level OD
- <https://opendataphilly.org/datasets/indego-bike-share-trips/>
- Quarterly CSVs, **every trip since 2015**: start/end station, timestamps.
- The single best open OD dataset in Philadelphia, and nobody uses it against
  transit. Bikeshare trips that run **parallel to a bus route** are a direct
  revealed preference against that bus — someone chose to pedal rather than
  ride. Cross those corridors with the slow segments from `analysis/speed.py`
  and you have a rider-side confirmation of the speed argument that costs
  nothing to produce.

### ✅ Philadelphia 311 service requests
- <https://opendataphilly.org/> — geocoded, timestamped, with free text.
- Transit-adjacent complaints (blocked bus stops, abandoned vehicles in bus
  lanes, broken shelters) map directly onto corridors. Noisy and biased toward
  people who complain, but it is real and it is free.

### ⚠️ Reddit (r/SEPTA, r/philadelphia)
- Official API, free tier, no scraping needed.
- Qualitative signal at a scale you cannot get from public meetings, and it
  reaches people who would never attend one — which matters, because the
  engagement process that reshaped this plan systematically over-weights
  current riders who can show up on a weeknight.
- Treat as hypothesis generation, never as evidence. Wildly unrepresentative.

### ❌ Google / Apple trip-planner queries — not obtainable
- **Nobody publishes trip-planner query logs.** Not Google, not Apple, not
  Transit. This is the thing you actually want and it does not exist publicly.
- **Google Trends**: an official API was [announced July 2025](https://developers.google.com/search/blog/2025/07/trends-api)
  but remains an application-gated alpha as of August 2026. More importantly
  the granularity is region/subregion — metro-level at best. Useless for
  route-level gap-finding. `pytrends` is unofficial and brittle. **Skip it.**
- **Scraping Maps directions at scale violates the ToS** and gets rate-limited
  and blocked. Not worth the exposure, and the resulting dataset would be
  unpublishable anyway.
- **Google/Apple Mobility Reports**: both discontinued in 2022. Historical CSVs
  still download and are useful for the 2019→2022 baseline shift (H5), nothing
  after.

### ❌ Uber / Lyft — mostly locked, and your instinct is right
- **Uber Movement shut down in 2023.** Archived extracts survive on Kaggle and
  GitHub, but Philadelphia coverage was always partial and it is now years
  stale. Do not build on it.
- Trip-level TNC data is not public anywhere. TransitCenter has campaigned for
  years for agencies to get [full trip data from Uber and Lyft](https://transitcenter.org/accept-no-substitutes-for-full-trip-data-from-uber-and-lyft/)
  and largely lost. Commercial resellers (Datarade, PTV, Urban SDK) will sell
  you something, at consultant prices.
- **One thread worth pulling:** TNCs report to the **PA Public Utility
  Commission**. Those filings are aggregate, but they are government records
  and therefore reachable under the Right-to-Know Law. Worth one request, not a
  pipeline.

### 🔨 Generate the surface instead — `analysis/unmet_demand.py`
The honest resolution: you cannot observe the queries, so **compute the answer
they would have given you.** Enumerate plausible trips with a gravity model
over block groups, then price each one by transit and by car. The ratio is the
whole finding.

Complete rather than sampled, no ToS exposure, reproducible by anyone, and it
prices the counterfactual SEPTA's boardings-based model cannot compute. See H6
in the README.

---

## The lever nobody uses: Pennsylvania Right-to-Know Law

SEPTA is a public agency subject to the [PA RTKL](https://www.openrecords.pa.gov/).
Requests are free to file and the agency has five business days to respond.
This is how you get inside the wall rather than working around it.

Worth requesting, roughly in order of value:

1. **The consultant's scope of work and contract for the Bus Revolution study.**
   The argument in the README — that cost-neutrality and a boardings objective
   determined the conclusion before any data was gathered — is currently an
   inference. **The scope of work would make it documentary.** A contract that
   specifies revenue-hour neutrality as a constraint is the single most
   valuable page in this entire project.
2. Technical appendices and model outputs not published with the plan.
3. The customer complaint database (the demand signal SEPTA already has and
   does not publish).
4. Stop-level APC data at finer time granularity than the published averages.
5. Board presentations and internal memos on route eliminations.

File #1 first. It is one email and it either proves the thesis or refutes it.

---

## Tier 3 — supporting

### 7. OpenDataPhilly
- <https://opendataphilly.org/categories/transportation/>
- Street centerlines, bike/bus lanes, crash data, parking regulations, land use.
- Bus-lane geometry intersected with the slow segments from `analysis/speed.py`
  answers: *are the slowest segments the ones without transit priority?* That is
  a one-chart argument if it holds.

### 8. OpenStreetMap
- Street network for routing. Needed to run **r5** or **OpenTripPlanner** for
  H3 isochrones.
- r5 (`r5py` in Python) is the practical choice — it is what TransitCenter-style
  access analyses use, and it is fast enough to sweep departure times, which is
  precisely the disaggregation the published equity analysis skipped.

### 9. The study's own documents
- <https://wwww.septa.org/initiatives/bus/> — plan, maps, technical appendices.
- SEPTA board minutes and the FY26 budget documents.
- Nelson\Nygaard's write-up: <https://www.nelsonnygaard.com/ideas/septa-bus-revolution>
- TransitCenter's 2024 equity analysis — **read this one closely and early**. It
  is the most serious independent work on the plan, it partly contradicts the
  intuition driving this project, and any argument you make has to survive it.
  Find out what departure times and metrics it used; H3 lives in that gap.

### 10. Phase 1 as implemented — SEPTA's own record of the change

Retrieved 2026-08-26; snapshotted in `data/phase1_changes.json`, with the
implications in `docs/phase1-cutover.md`. These are the primary documents for
the before/after design and they say more than the elimination list does.

- <https://wwww.septa.org/news/bus-metro-schedules/> — the schedule change post.
  Carries a schedule PDF per route, grouped by effective date: 92 routes on
  Aug 23, 61 on Aug 24. An authoritative post-cutover roster, and a free check
  on the GTFS feed.
- <https://wwww.septa.org/initiatives/bus/phase-one/> — the route-by-route
  change table: 26 routes, with SEPTA's stated alternative for each
  elimination. That table turns `analysis/absorption.py` from an inference into
  a comparison against a claim SEPTA made in writing.
- Annual Service Plan FY27 (PDF) — the document that authorised Phase 1:
  <https://wwww.septa.org/wp-content/uploads/page/communication/SEPTA-FY27_ASPBook_Aug2026.pdf>
- Phase 1 Route Change Guide (PDF):
  <https://wwww.septa.org/wp-content/uploads/page/communication/2026-08-03-Phase-1-Report-Book.pdf>
- <https://wwww.septa.org/news/m-shuttle-busing/> — the M is a substitute bus
  from 2026-08-01 to 2026-12-19, with a third outage in early 2027. Not
  optional reading: it is the confound that spans the entire natural
  experiment.

> **The four-w gotcha, and it is load-bearing.** `www.septa.org` is an Angular
> shell that returns the same 9,865 bytes with the same `ETag` for *every*
> path — homepage, plan page, news post, all identical. Anything that fetches
> or hashes a `www.septa.org` URL is reading the SPA shell, not the page.
> Content is served by the WordPress origin at `wwww.septa.org` (four w's;
> SEPTA's own `septaWPUrl`), and `wwww.septa.org/wp-json/wp/v2/posts` is a
> public read-only API — `?slug=<slug>&_fields=id,modified_gmt` is the cheapest
> reliable change signal on the site. The `pages` endpoint requires auth; posts
> do not. Note that Cloudflare re-randomises email-obfuscation tokens on every
> response, so raw HTML hashes churn unless you strip them (see
> `Source.strip` in `scripts/watch_sources.py`).
>
> This had already cost something: `watch_sources` watched
> `https://www.septa.org/initiatives/bus/` for "the plan itself changed," and
> could only ever have fired on a front-end redeploy. Phase 1 was announced,
> approved and implemented without it noticing. Fixed 2026-08-26.

---

## Suggested build order

1. Start `ingest/archive_rt.py`. Today. Everything else can wait; this cannot.
2. Snapshot the current `gtfs_public.zip` (`python -m ingest.archive_static`),
   and pull pre-change versions from Transitland for the baseline.
3. Run `analysis/speed.py` on current GTFS → the bus-hours number for H2.
4. Pull NTD cost-per-revenue-hour → convert H2 to dollars.
5. Pull stop-level ridership + ACS + LODES, build the enriched stop table →
   `analysis/suppression.py` for H1.
6. Stand up r5 → H3 isochrones at 8am, 11pm, and 5am, disaggregated to block
   groups and weighted by zero-car households.

Steps 3–4 alone produce a publishable claim. Do not wait for the full pipeline
before writing anything down.
