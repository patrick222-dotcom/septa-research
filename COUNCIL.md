# Background council: architecture

A standing process that keeps the analysis current without you driving it.
Objective is **analytical**: converge on defensible H1–H6 findings. Autonomy is
**draft PRs only** — nothing reaches the main line unreviewed.

## The dividing line

The single most important design decision is what does *not* get a model.

| Layer | Runs | Cost | Examples |
|---|---|---|---|
| **Deterministic** | cron, no LLM | ~free | polling GTFS-RT, hashing source URLs, re-running `speed.py`, committing state |
| **Judgment** | LLM, event-driven | metered | "does this change matter?", "is this finding real?", "what source are we missing?" |

Checking whether a URL moved is a hash comparison. A model in that loop burns
tokens, adds latency, and makes a job that must run reliably for months
nondeterministic. `scripts/watch_sources.py` has no model in it and never
should. The model is invoked *after* it reports a change, to decide whether the
change matters.

Rule of thumb: **if the correct output is computable, compute it.** Reserve the
model for questions where a reasonable expert could disagree.

## The four jobs you scoped

1. **Monitor known sources** → `scripts/watch_sources.py` + `septa-watch-sources.yml`.
   Fully deterministic. Daily. Opens an issue on change; a model triages the issue.
2. **Discover new datasets** → genuinely needs a model. Open-ended search plus a
   relevance judgment. Weekly at most; this is the lowest-yield-per-token job
   and it repeats itself if run more often. Have it propose additions to
   `SOURCES.md` as a draft PR, with a stated reason per source.
3. **Iterate the analysis** → the highest-value model work. Triggered by *data
   landing*, not by the clock: when the watcher sees new ridership or a new
   Indego quarter, re-run the affected hypothesis and write up what moved.
4. **Track the public record** → board minutes, news, RTKL responses. Cheap and
   high-signal, because the plan itself changing invalidates work silently.
   Deterministic fetch, model summarization.

## Model assignment

- **Sonnet** for bounded work with a clear success condition: summarizing a
  board document, checking a source against inclusion criteria, drafting a
  changelog. Most council volume is this.
- **Opus** for synthesis and adversarial review: does this finding survive
  scrutiny, does the argument still hold, what did we get wrong. Low volume,
  high stakes.
- Nothing above Sonnet in a loop that fires on a schedule. Scheduled Opus work
  is how a background process quietly becomes expensive.

## Guardrails that matter

- **Draft PRs only.** No merges, no pushes to the default branch. A bad
  analytical call that compounds silently across runs is the failure mode to
  design against, and review is the only real defense.
- **One PR per finding**, not per run. A weekly "here is everything" PR does
  not get read.
- **Cite or omit.** Every claim in a generated PR names the file and query that
  produced it. An unciteable finding is a hallucination you have not caught yet.
- **Log what was skipped.** If a job caps at top-N or drops a source, say so.
  Silent truncation reads as "covered everything."
- **Never auto-update `SOURCES.md` verdicts.** A model deciding a dead source is
  alive again, unreviewed, corrupts the inventory the whole project rests on.

## Infrastructure reality

The repo is **private**, which constrains this more than anything else:

- Private repos get **2,000 Actions minutes/month**. Continuous RT archiving
  needs ~43,200. Not feasible.
- **GitHub Pages does not work on private free repos** (needs Pro).

Both constraints disappear if the SEPTA project moves to **its own public
repo** — unlimited Actions minutes, free Pages, and the work becomes citable,
which for advocacy is a feature. That is the recommended path.

Until then:

| Job | Where | Why |
|---|---|---|
| RT archiver | **VPS / Raspberry Pi** | Needs a real daemon. Actions caps jobs at 6h, drops scheduled runs under load, and disables cron after 60 days of repo inactivity — every one of which is silent data loss on an unrepeatable capture. |
| Tests | Actions | Seconds per run. Fits easily. |
| Source watch | Actions | ~1 min/day. Fits easily. |
| Analysis reruns | Actions | Event-driven, minutes per run. |
| Archive storage | **Object storage** (R2/B2/S3) | Not git. Cloudflare R2 has no egress fees, which matters if the dataset gets attention. Actions artifacts expire in 90 days — a stopgap, not a home. |

`septa-archive-rt.yml` exists as a backstop and documents all of this at the
top of the file. **It is not a substitute for a real daemon during the
August 2026 phase-1 window.**

## Bootstrapping order

1. Get the archiver running somewhere persistent. Everything else can wait a
   week; this cannot — phase 1 is this month and the capture is unrepeatable.
2. Enable `septa-tests.yml` and `septa-watch-sources.yml`. Both nearly free.
3. Run H2 on current GTFS, get the bus-hours number, and write it down.
4. Only then add model-driven jobs. A council with nothing to reason about
   generates plausible-sounding noise.

Step 4 last is deliberate. The temptation is to build the orchestration first
because it is the interesting part; the result is agents with no data,
confidently summarizing each other.
