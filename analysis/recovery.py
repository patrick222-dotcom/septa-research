"""H7: the routes the redesign calls low-ridership were cut for months first.

THE FINDING THIS TESTS
----------------------
On 2025-08-24 SEPTA eliminated 32 bus routes to close a $213M deficit. Service
was restored after the Commonwealth freed capital funds for operations. Then the
New Bus Network permanently eliminates seven routes on 2026-08-23.

All seven Phase-1 routes are on the 2025 cut list. Six of seven Phase-2 routes
are too.

That overlap admits two readings, and they have opposite implications:

  **Convergent validity.** Two independent processes — an emergency budget
  triage and a multi-year network study — identified the same weak routes.
  That would be mild evidence the redesign got it right.

  **Manufactured evidence.** A route that disappeared for months does not come
  back to its old ridership. Riders rearrange, and many do not return quickly.
  If the case for permanent elimination cites ridership measured *after* that
  episode, the episode produced the evidence. Cut the route, watch ridership
  collapse, cite the collapse.

WHAT SEPARATES THEM
-------------------
Whether these routes recovered *like other routes did*. Every route lost riders
in 2025 — fares rose 21.5%, service fell 20% system-wide. So a raw
before/after ratio conflates route-specific damage with a system-wide shock.

The estimand is **relative recovery**: how a route recovered compared with
routes that were never cut.

    recovery(route)  = boardings_post / boardings_pre
    relative(route)  = recovery(route) / recovery(never-cut baseline)

`relative ≈ 1` means the route came back like everything else — the cut left no
lasting mark, and the low-ridership claim stands on its own. `relative << 1`
means the route is still carrying damage from having been eliminated, and its
current ridership is not a measure of demand.

This is a difference-in-differences in spirit: never-cut routes absorb the
common shock, leaving the cut-specific effect.

HONEST LIMITS
-------------
Assignment was not random — SEPTA cut routes it believed were weakest, so cut
routes may have been on worse trajectories already. Check pre-period trends
before claiming the gap is caused by the cut. And this cannot separate "riders
have not returned yet" from "riders are gone for good"; only a longer series can.

Inputs
------
Stop-level or route-level ridership with columns:
    route, boardings, period
`period` is any label; you name which is pre and which is post at the CLI.
SEPTA publishes fall files 2014-present plus a Summer 2025 stop summary.

Usage
-----
    python -m analysis.recovery --ridership data/raw/ridership.csv \\
        --pre fall2023 --post fall2026
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DERIVED_DIR, ELIMINATED_2025, NBN_PHASES  # noqa: E402

log = logging.getLogger("recovery")

# Below this, a route recovered materially worse than the system did.
DAMAGED_THRESHOLD = 0.85


def normalize_route(r) -> str:
    """SEPTA route ids appear as '35', 35, ' 35 ', 'BLVD DIR'. Compare as
    upper-cased trimmed strings or the joins silently drop routes."""
    s = str(r).strip().upper()
    return s[:-2] if s.endswith(".0") and s[:-2].isdigit() else s


def cut_and_nbn_sets() -> tuple[set[str], set[str]]:
    cut = {normalize_route(r) for r in ELIMINATED_2025}
    nbn = {normalize_route(r) for phase in NBN_PHASES.values() for r in phase}
    return cut, nbn


def overlap_report() -> dict:
    cut, nbn = cut_and_nbn_sets()
    per_phase = {
        phase: sorted({normalize_route(r) for r in routes} & cut)
        for phase, routes in NBN_PHASES.items()
    }
    return {
        "n_cut_2025": len(cut),
        "n_nbn_eliminated": len(nbn),
        "n_in_both": len(cut & nbn),
        "share_of_nbn_previously_cut": len(cut & nbn) / max(len(nbn), 1),
        "by_phase": {
            phase: {
                "routes": sorted({normalize_route(r) for r in NBN_PHASES[phase]}),
                "previously_cut": hits,
                "share": len(hits) / max(len(NBN_PHASES[phase]), 1),
            }
            for phase, hits in per_phase.items()
        },
    }


def route_totals(ridership: pd.DataFrame, period: str) -> pd.Series:
    """Total boardings per route in one period."""
    for col in ("route", "boardings", "period"):
        if col not in ridership.columns:
            raise ValueError(f"ridership table missing column '{col}'")
    sub = ridership[ridership["period"].astype(str) == period].copy()
    if sub.empty:
        raise ValueError(
            f"no rows for period '{period}'. available: "
            f"{sorted(ridership['period'].astype(str).unique())[:10]}"
        )
    sub["route"] = sub["route"].map(normalize_route)
    sub["boardings"] = pd.to_numeric(sub["boardings"], errors="coerce")
    return sub.groupby("route")["boardings"].sum()


def compute_recovery(
    ridership: pd.DataFrame, pre: str, post: str, min_pre_boardings: float = 50.0
) -> tuple[pd.DataFrame, dict]:
    """Recovery per route, normalized against routes never cut in 2025."""
    pre_t, post_t = route_totals(ridership, pre), route_totals(ridership, post)
    cut, nbn = cut_and_nbn_sets()

    df = pd.DataFrame({"pre": pre_t, "post": post_t}).dropna()
    # Tiny routes produce meaningless ratios and dominate the tails.
    df = df[df["pre"] >= min_pre_boardings]
    if df.empty:
        raise ValueError("no routes cleared min_pre_boardings — check inputs")

    df["was_cut_2025"] = df.index.isin(cut)
    df["nbn_eliminated"] = df.index.isin(nbn)
    df["recovery"] = df["post"] / df["pre"]

    baseline_routes = df[~df["was_cut_2025"]]
    if baseline_routes.empty:
        raise ValueError("no never-cut routes to form a baseline")
    # Ridership-weighted so a handful of tiny routes cannot set the baseline.
    baseline = float(baseline_routes["post"].sum() / baseline_routes["pre"].sum())

    df["relative_recovery"] = df["recovery"] / baseline
    df["damaged"] = df["was_cut_2025"] & (df["relative_recovery"] < DAMAGED_THRESHOLD)

    cut_rows = df[df["was_cut_2025"]]
    both = df[df["was_cut_2025"] & df["nbn_eliminated"]]
    stats = {
        "baseline_recovery_never_cut": baseline,
        "n_routes": len(df),
        "n_cut_2025": int(df["was_cut_2025"].sum()),
        "n_nbn_eliminated": int(df["nbn_eliminated"].sum()),
        "median_relative_recovery_cut": float(cut_rows["relative_recovery"].median())
        if len(cut_rows) else float("nan"),
        "median_relative_recovery_cut_and_nbn": float(both["relative_recovery"].median())
        if len(both) else float("nan"),
        "n_damaged": int(df["damaged"].sum()),
    }
    return df.sort_values("relative_recovery"), stats


def interpret(stats: dict) -> str:
    """Say what the numbers support — including when they refute the hypothesis."""
    med = stats["median_relative_recovery_cut_and_nbn"]
    if np.isnan(med):
        return ("No routes are both 2025-cut and NBN-eliminated in this data. "
                "Check that route ids match between the ridership file and config.")
    if med >= 0.95:
        return ("Routes slated for elimination recovered about as well as routes "
                "never cut. The 'manufactured evidence' reading is NOT supported — "
                "say so. The low-ridership claim stands on its own here.")
    if med >= DAMAGED_THRESHOLD:
        return ("Mild shortfall. Suggestive but not strong; do not lead with it. "
                "Widen the series before drawing a conclusion.")
    return (f"Routes slated for elimination recovered at {med:.0%} of the rate of "
            "never-cut routes. Their current ridership carries damage from having "
            "been eliminated, so citing it as evidence of low demand is circular. "
            "Before publishing, check pre-2025 trends — assignment was not random, "
            "and these routes may already have been declining.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--ridership", type=Path,
                   help="CSV/parquet with route, boardings, period")
    p.add_argument("--pre", help="period label before the 2025 cuts")
    p.add_argument("--post", help="period label after restoration")
    p.add_argument("--min-pre-boardings", type=float, default=50.0)
    p.add_argument("--out", type=Path, default=DERIVED_DIR / "recovery.parquet")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    rep = overlap_report()
    print("=== 2025 budget cuts vs New Bus Network eliminations ===")
    print(f"  routes cut in Aug 2025           {rep['n_cut_2025']}")
    print(f"  routes NBN eliminates            {rep['n_nbn_eliminated']}")
    print(f"  in both lists                    {rep['n_in_both']} "
          f"({rep['share_of_nbn_previously_cut']:.0%} of NBN eliminations)")
    for phase, d in rep["by_phase"].items():
        print(f"    {phase}: {len(d['previously_cut'])}/{len(d['routes'])} previously cut "
              f"— {', '.join(d['previously_cut']) or 'none'}")

    if not (args.ridership and args.pre and args.post):
        print("\nSupply --ridership/--pre/--post to test whether these routes "
              "recovered like everything else.")
        print("Stop-level files: https://opendataphilly.org/datasets/septa-ridership-statistics/")
        return 0

    rid = (pd.read_parquet(args.ridership) if args.ridership.suffix == ".parquet"
           else pd.read_csv(args.ridership))
    df, stats = compute_recovery(rid, args.pre, args.post, args.min_pre_boardings)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(args.out)

    print(f"\n=== recovery, {args.pre} -> {args.post} ===")
    for k, v in stats.items():
        print(f"  {k:36s} {v:,.3f}" if isinstance(v, float) else f"  {k:36s} {v:,}")

    print("\n=== NBN-eliminated routes that were also cut in 2025 ===")
    both = df[df["was_cut_2025"] & df["nbn_eliminated"]]
    if len(both):
        print(both[["pre", "post", "recovery", "relative_recovery", "damaged"]]
              .to_string())

    print(f"\n{interpret(stats)}")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
