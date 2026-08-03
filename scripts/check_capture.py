"""Inspect what the archive actually contains. Run after the first poll, then
again after a day or two.

Answers the questions that decide what analysis is possible:

  * Is `occupancy_status` populated? That is the direct crowding measure for H8.
    If SEPTA leaves it empty, crowding has to be inferred from headway adherence
    and bunching instead — worth knowing in week one, not in September.

  * Are the New Bus Network Phase-1 routes actually running? If 35/47M/62/78/80/
    89/106 do not appear, there is no pre-period to capture and the whole
    before/after design needs rethinking.

  * How much disk is this really using, at the observed row rate?

Usage
-----
    python -m scripts.check_capture
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import NBN_PHASES, RAW_DIR  # noqa: E402

# GTFS-RT OccupancyStatus enum, for readable output.
OCCUPANCY = {
    0: "EMPTY", 1: "MANY_SEATS_AVAILABLE", 2: "FEW_SEATS_AVAILABLE",
    3: "STANDING_ROOM_ONLY", 4: "CRUSHED_STANDING_ROOM_ONLY",
    5: "FULL", 6: "NOT_ACCEPTING_PASSENGERS",
}


def _load(feed: str, root: Path) -> pd.DataFrame:
    base = root / "rt" / feed
    files = sorted(base.rglob("*.parquet")) if base.exists() else []
    if not files:
        return pd.DataFrame()
    # Cap the read so this stays fast once the archive is large.
    return pd.concat([pd.read_parquet(f) for f in files[-200:]], ignore_index=True)


def main() -> int:
    root = RAW_DIR
    print(f"archive root: {root}\n")

    total_bytes = sum(f.stat().st_size for f in root.rglob("*.parquet"))
    n_files = len(list(root.rglob("*.parquet")))
    print(f"{n_files:,} parquet files, {total_bytes/1e6:.1f} MB on disk\n")

    vp = _load("vehicle_positions", root)
    if vp.empty:
        print("No vehicle_positions captured yet. Run: python -m ingest.archive_rt --once")
        return 1

    polls = vp["fetched_at"].nunique()
    print(f"=== vehicle_positions ({len(vp):,} rows over {polls} poll(s)) ===")
    print(f"  distinct vehicles : {vp['vehicle_id'].nunique():,}")
    print(f"  distinct routes   : {vp['route_id'].nunique():,}")

    # --- the H8 question ---
    print("\n=== occupancy_status (crowding measure for H8) ===")
    if "occupancy_status" not in vp.columns or vp["occupancy_status"].isna().all():
        print("  NOT POPULATED. SEPTA does not publish occupancy in this feed.")
        print("  Fall back to headway adherence and bunching from trip_updates,")
        print("  or request APC load data under the Right-to-Know Law.")
    else:
        counts = vp["occupancy_status"].value_counts(dropna=False)
        filled = vp["occupancy_status"].notna().mean()
        print(f"  populated on {filled:.0%} of rows")
        for val, n in counts.items():
            label = OCCUPANCY.get(val, "NULL" if pd.isna(val) else f"code {val}")
            print(f"    {label:28s} {n:>7,}")
        if filled > 0.5:
            print("  -> Crowding is directly measurable. This is the strong version of H8.")

    # --- the pre-period question ---
    print("\n=== New Bus Network routes present in the feed ===")
    seen = {str(r).strip().upper() for r in vp["route_id"].dropna()}
    for phase, routes in NBN_PHASES.items():
        want = {str(r).strip().upper() for r in routes}
        present = sorted(want & seen)
        missing = sorted(want - seen)
        print(f"  {phase}: {len(present)}/{len(want)} running")
        if present:
            print(f"    present: {', '.join(present)}")
        if missing:
            print(f"    ABSENT : {', '.join(missing)}")
    if not ({str(r).upper() for r in NBN_PHASES['2026-08']} & seen):
        print("\n  WARNING: no Phase-1 routes in this sample. Either they are not")
        print("  running right now (check the hour) or they are already withdrawn.")
        print("  If withdrawn, the pre-period does not exist and the design changes.")

    # --- storage, at the observed rate ---
    tu = _load("trip_updates", root)
    if polls and not tu.empty:
        per_poll = (len(vp) + len(tu)) / polls
        per_day = per_poll * 3 * 60 * 18   # 3 polls/min, 18 service hours
        print(f"\n=== projected volume at the observed rate ===")
        print(f"  rows per poll     : {per_poll:,.0f}")
        print(f"  rows per day      : {per_day:,.0f}")
        print(f"  raw MB per day    : {total_bytes/max(n_files,1)*3*60*18/1e6:,.0f}")
        print("  Run `python -m ingest.compact --dry-run` after a full day for the")
        print("  compacted figure, which is what actually lands on disk long term.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
