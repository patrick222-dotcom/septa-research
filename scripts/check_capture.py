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

import argparse
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import NBN_PHASES, RAW_DIR  # noqa: E402

# Filenames carry the UTC poll time, so continuity can be measured without
# opening a single parquet file.
POLL_TS_RE = re.compile(r"-(\d{8}T\d{6})Z\.parquet$")

# America/New_York. Fixed offset rather than zoneinfo: the pre-period is entirely
# within EDT, and a missing tzdata on a fresh host should not break the check
# that tells you the host is broken.
LOCAL = timezone(timedelta(hours=-4))

# A poll is "missed" once the interval exceeds this. The runner polls every 20s,
# so 90s is three missed polls -- beyond jitter, short of a real outage.
GAP_THRESHOLD_S = 90

# Stale for this long means the archiver is not running right now.
STALE_S = 300

AM_PEAK = range(6, 9)
PM_PEAK = range(15, 19)

# GTFS-RT OccupancyStatus enum, for readable output.
OCCUPANCY = {
    0: "EMPTY", 1: "MANY_SEATS_AVAILABLE", 2: "FEW_SEATS_AVAILABLE",
    3: "STANDING_ROOM_ONLY", 4: "CRUSHED_STANDING_ROOM_ONLY",
    5: "FULL", 6: "NOT_ACCEPTING_PASSENGERS",
}


def poll_times(root: Path, feed: str) -> list[datetime]:
    """Every poll time for a feed, from filenames. Cheap at any archive size."""
    base = root / "rt" / feed
    if not base.exists():
        return []
    out = []
    for f in base.rglob("*.parquet"):
        m = POLL_TS_RE.search(f.name)
        if m:
            out.append(datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
                       .replace(tzinfo=timezone.utc))
    return sorted(out)


def report_continuity(root: Path, feed: str = "vehicle_positions") -> int:
    """Is the capture actually continuous?

    This is the question `_load` cannot answer: it reads only the most recent
    files, so an archiver that stopped for a day and resumed looks exactly like
    one that never stopped. That blind spot hid a 22.9 h gap for two days, on a
    capture that cannot be recollected. Gaps are measured from filenames across
    the whole archive.
    """
    ts = poll_times(root, feed)
    print(f"=== continuity ({feed}) ===")
    if not ts:
        print("  no timestamped polls found")
        return 1

    now = datetime.now(timezone.utc)
    age = (now - ts[-1]).total_seconds()
    print(f"  first poll : {ts[0]:%Y-%m-%d %H:%M}Z")
    print(f"  last poll  : {ts[-1]:%Y-%m-%d %H:%M}Z  ({age/60:.1f} min ago)")

    deltas = [(ts[i] - ts[i - 1]).total_seconds() for i in range(1, len(ts))]
    gaps = [(ts[i], d) for i, d in enumerate(deltas, start=1) if d > GAP_THRESHOLD_S]
    span = (ts[-1] - ts[0]).total_seconds()
    lost = sum(d for _, d in gaps)
    if span > 0:
        print(f"  span       : {span/3600:.1f} h, of which {lost/3600:.1f} h missing")
        print(f"  UPTIME     : {1 - lost/span:.1%}  ({len(gaps)} gap(s) over {GAP_THRESHOLD_S}s)")
    for end, d in sorted(gaps, key=lambda g: -g[1])[:5]:
        start = end - timedelta(seconds=d)
        print(f"    {d/3600:6.2f} h  {start.astimezone(LOCAL):%m-%d %H:%M} -> "
              f"{end.astimezone(LOCAL):%m-%d %H:%M} local")

    # Peak coverage is what the before/after design actually consumes. Uptime can
    # look respectable while every peak is missing, which is what happened here:
    # 10.5% uptime, and zero minutes of AM peak across three days.
    mins: dict[tuple, float] = defaultdict(float)
    for i in range(1, len(ts)):
        d = (ts[i] - ts[i - 1]).total_seconds()
        if d <= GAP_THRESHOLD_S:
            loc = ts[i].astimezone(LOCAL)
            mins[(loc.date(), loc.hour)] += d / 60
    days = sorted({d for d, _ in mins})
    if days:
        am = sum(v for (_, h), v in mins.items() if h in AM_PEAK)
        pm = sum(v for (_, h), v in mins.items() if h in PM_PEAK)
        print(f"\n  peak coverage over {len(days)} local day(s):")
        print(f"    AM peak 6-9am : {am:6.0f} of {len(days)*180:,} min  "
              f"({am/(len(days)*180):5.0%})")
        print(f"    PM peak 3-7pm : {pm:6.0f} of {len(days)*240:,} min  "
              f"({pm/(len(days)*240):5.0%})")

    if age > STALE_S:
        print(f"\n  STALE: nothing captured for {age/60:.0f} min. The archiver is not")
        print("  running, or the host slept. On a laptop check mains power first:")
        print("  Modern Standby suspends the machine without killing the process,")
        print("  so a live PID proves nothing.")
        return 1
    print("\n  Capture is live.")
    return 0


def _load(feed: str, root: Path) -> pd.DataFrame:
    base = root / "rt" / feed
    files = sorted(base.rglob("*.parquet")) if base.exists() else []
    if not files:
        return pd.DataFrame()
    # Cap the read so this stays fast once the archive is large.
    return pd.concat([pd.read_parquet(f) for f in files[-200:]], ignore_index=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument(
        "--root", type=Path, default=RAW_DIR,
        help="archive to inspect. Accepts a UNC path, so the capture host can be "
             r"checked from another machine on the LAN: --root \\OLDLAPTOP\septa\data\raw",
    )
    p.add_argument(
        "--quiet", action="store_true",
        help="continuity only, no feed contents. Fast over a network share, and "
             "the right mode for a scheduled watchdog -- exit 0 means capturing.",
    )
    args = p.parse_args(argv)

    root = args.root
    if not root.exists():
        print(f"archive root not found: {root}")
        print("If this is a network path, check the host is awake and the share is")
        print("reachable. An unreachable share and a dead archiver look the same")
        print("from here, which is worth knowing before you trust a green result.")
        return 1
    print(f"archive root: {root}\n")

    # First, because a stale archiver makes everything below it stale too.
    stale = report_continuity(root)
    if args.quiet:
        return stale
    print()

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
    # Non-zero when the capture is stale, so this can be scheduled as a watchdog
    # rather than only ever read by a human who remembered to look.
    return stale


if __name__ == "__main__":
    raise SystemExit(main())
