"""Compact the raw poll archive. Typically 10-20x smaller, losslessly.

WHY NOT A CUSTOM ENCODING
-------------------------
The instinct to invent a compact object encoding is reasonable but the win is
already available for free — parquet does dictionary encoding, run-length
encoding, and delta encoding natively when the dtypes let it. Hand-rolling a
code table would duplicate that and make the archive unreadable by every tool
that speaks parquet, which is a bad trade on data you intend to publish.

The actual bloat is three things, none of them the encoding:

1. **File count.** Polling every 20s writes ~4,320 files per feed per day. A
   parquet file carries a footer, schema, and per-column statistics; at a few
   hundred rows that overhead dominates, and compression never amortises
   because each row group is tiny. This is the single biggest factor.

2. **Repeat rows.** Buses report every ~30s but we poll every 20s, so the same
   `vehicle_ts` is captured two or three times. Trip updates are far worse:
   every poll re-sends predictions for every upcoming stop of every active
   trip, and those predictions mostly do not change between polls.

3. **Wide dtypes.** float64 for a latitude that has ~1e-5 real precision, and
   object-dtype strings for route ids drawn from a set of ~130 values.

WHAT COMPACTION DOES
--------------------
Collapses repeats into a single row carrying `first_seen` and `last_seen`, so
"this observation was current from T1 to T2" is preserved rather than stored as
N identical rows. That is lossless for every analysis in this repo — nothing
asks how many times we happened to poll during an unchanged interval.

Then casts to categorical and narrower numerics, and writes one file per feed
per day with a large row group.

Usage
-----
    python -m ingest.compact --dry-run              # measure, change nothing
    python -m ingest.compact                        # compact all complete days
    python -m ingest.compact --delete-source        # reclaim space after verifying
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import RAW_DIR  # noqa: E402

log = logging.getLogger("compact")

# Columns that identify a distinct observation. Everything else is either
# derived or is the poll timestamp we are collapsing over.
DEDUP_KEYS = {
    # A vehicle report is fully identified by which bus reported and when *it*
    # said so. Position and status are attributes of that report, not part of
    # its identity — including them would make dedup fragile to float noise and
    # miss the repeats entirely.
    "vehicle_positions": ["vehicle_id", "vehicle_ts"],
    # A prediction is distinct when the predicted time or delay changes.
    "trip_updates": ["trip_id", "stop_id", "stop_sequence", "predicted_time",
                     "delay_s", "schedule_relationship"],
    # Alerts persist for days; the text and window identify them.
    "service_alerts": ["alert_id", "route_id", "stop_id", "active_start",
                       "active_end", "effect", "cause"],
    "transitview": ["vehicle_id", "route_id", "trip_id", "lat", "lon", "late_min"],
}

# Low-cardinality string columns worth dictionary-encoding.
CATEGORICAL = ["route_id", "direction_id", "current_status", "occupancy_status",
               "schedule_relationship", "effect", "cause", "start_date"]


def compact_frame(df: pd.DataFrame, feed: str) -> pd.DataFrame:
    """Collapse repeat observations, preserving the interval they spanned."""
    if df.empty:
        return df
    keys = [k for k in DEDUP_KEYS.get(feed, []) if k in df.columns]
    if not keys:
        log.warning("no dedup keys for feed %r — storing as-is", feed)
        return df

    df = df.sort_values("fetched_at")
    # dropna=False: a null vehicle_ts or stop_id is a real, distinct state, and
    # dropping those groups would silently discard rows.
    #
    # transform + drop_duplicates rather than agg + merge: merging back on the
    # key columns breaks when a key is entirely null (groupby returns it as
    # float64 against an object column), and that is a state the live feed
    # really produces.
    g = df.groupby(keys, dropna=False, sort=False)["fetched_at"]
    df = df.assign(
        first_seen=g.transform("min"),
        last_seen=g.transform("max"),
        poll_count=g.transform("size"),
    )
    return df.drop_duplicates(subset=keys).drop(columns=["fetched_at"])


def shrink_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    for col in CATEGORICAL:
        if col in df.columns:
            df[col] = df[col].astype("category")
    for col in ("lat", "lon", "bearing", "speed", "late_min", "offset_s"):
        if col in df.columns:
            # float32 holds ~7 significant digits; GTFS-RT positions are float32
            # at the source, so this discards nothing real.
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float32")
    for col in ("stop_sequence", "delay_s", "poll_count"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int32")
    return df


def _day_dirs(root: Path, feed: str) -> list[Path]:
    base = root / "rt" / feed
    return sorted(d for d in base.glob("dt=*") if d.is_dir()) if base.exists() else []


def compact_day(day_dir: Path, feed: str, dry_run: bool = False,
                delete_source: bool = False) -> dict:
    files = sorted(day_dir.glob(f"{feed}-*.parquet"))
    if not files:
        return {"day": day_dir.name, "skipped": "no source files"}

    before_bytes = sum(f.stat().st_size for f in files)
    df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    rows_before = len(df)

    df = shrink_dtypes(compact_frame(df, feed))
    out_path = day_dir.parent / f"{feed}-{day_dir.name.removeprefix('dt=')}.parquet"

    stats = {
        "day": day_dir.name, "files": len(files),
        "rows_before": rows_before, "rows_after": len(df),
        "bytes_before": before_bytes,
    }
    if dry_run:
        stats["bytes_after"] = None
        return stats

    df.to_parquet(out_path, index=False, compression="zstd", row_group_size=200_000)
    stats["bytes_after"] = out_path.stat().st_size
    stats["ratio"] = before_bytes / max(stats["bytes_after"], 1)

    if delete_source:
        # Only after the compacted file exists and reads back — losing an
        # unrepeatable archive to an over-eager cleanup is the worst outcome here.
        check = pd.read_parquet(out_path)
        if len(check) != len(df):
            raise RuntimeError(f"verification failed for {out_path}; keeping sources")
        shutil.rmtree(day_dir)
        stats["deleted_source"] = True
    return stats


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--root", type=Path, default=RAW_DIR)
    p.add_argument("--feeds", default="vehicle_positions,trip_updates,service_alerts")
    p.add_argument("--dry-run", action="store_true", help="measure without writing")
    p.add_argument("--delete-source", action="store_true",
                   help="remove per-poll files after verifying the compacted file")
    p.add_argument("--include-today", action="store_true",
                   help="also compact today (default skips it — it is still being written)")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    today = datetime.now(timezone.utc).strftime("dt=%Y-%m-%d")

    total_before = total_after = 0
    for feed in (f.strip() for f in args.feeds.split(",") if f.strip()):
        for day_dir in _day_dirs(args.root, feed):
            if day_dir.name == today and not args.include_today:
                log.info("skipping %s/%s (still being written)", feed, day_dir.name)
                continue
            s = compact_day(day_dir, feed, args.dry_run, args.delete_source)
            if "skipped" in s:
                continue
            total_before += s["bytes_before"]
            total_after += s.get("bytes_after") or 0
            log.info(
                "%s %s: %d files, %s rows -> %s rows%s",
                feed, s["day"], s["files"], f"{s['rows_before']:,}",
                f"{s['rows_after']:,}",
                f", {s['bytes_before']/1e6:.1f}MB -> {s['bytes_after']/1e6:.1f}MB "
                f"({s['ratio']:.1f}x)" if s.get("bytes_after") else " (dry run)",
            )

    if total_before:
        print(f"\ntotal {total_before/1e6:.1f} MB"
              + (f" -> {total_after/1e6:.1f} MB ({total_before/max(total_after,1):.1f}x)"
                 if total_after else " (dry run — nothing written)"))
    else:
        print("nothing to compact")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
