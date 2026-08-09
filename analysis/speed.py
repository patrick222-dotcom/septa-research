"""H2: bus speed is the free lever the redesign left on the table.

THE ARGUMENT
------------
A cost-neutral network redesign can only move service around. But service is
bought in *bus-hours*, and how much service a bus-hour buys depends entirely on
speed. Speed up the bus and you get frequency for free -- no new operators, no
new buses, no new money.

The redesign holds running speed fixed and reallocates routes around it. That
treats the largest available lever as a constant. This module sizes that lever
from GTFS alone, so you can put a number next to the redesign's claimed savings.

WHAT IT COMPUTES
----------------
1. Scheduled speed for every stop-to-stop segment, by route and time of day.
2. The slowest segments, ranked by *bus-hours burned* -- not by slowness.
   A crawling segment nobody runs is a curiosity; a mildly slow segment on a
   6-minute-headway trunk is where the money is.
3. A counterfactual: if the worst segments were brought up to a target speed,
   how many annual bus-hours are freed, and what does that buy?

The headline number is bus-hours, because bus-hours convert directly to dollars
(via NTD cost-per-revenue-hour) and to frequency. That makes it directly
comparable to the redesign's own savings claim.

CAVEAT WORTH STATING OUT LOUD
-----------------------------
Scheduled speed is not observed speed. Schedules absorb congestion as padding,
so this is a *lower bound* on the prize -- real delay is worse than the
timetable admits. Once you have RT archives, rerun with observed times and the
gap between the two numbers is itself a finding (it measures how much padding
SEPTA has baked in to hide unreliability).

Usage
-----
    python -m analysis.speed --gtfs data/raw/gtfs_static
    python -m analysis.speed --gtfs data/raw/gtfs_static --target-mph 12 --top 30
"""

from __future__ import annotations

import argparse
import logging
import io
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DERIVED_DIR  # noqa: E402

log = logging.getLogger("speed")

EARTH_RADIUS_MI = 3958.7613

# Segments shorter than this are dominated by GPS/stop-placement noise and
# produce absurd speeds; longer than this usually means an express hop.
MIN_SEGMENT_MI = 0.02
MAX_SEGMENT_MI = 5.0
# A scheduled segment speed above this is a timetable artifact, not a bus.
MAX_PLAUSIBLE_MPH = 60.0

TIME_PERIODS = [
    ("early", 0, 6),
    ("am_peak", 6, 9),
    ("midday", 9, 15),
    ("pm_peak", 15, 18),
    ("evening", 18, 22),
    ("night", 22, 30),  # GTFS encodes post-midnight service as 24:00-30:00
]


# ------------------------------------------------------------------ io


def load_gtfs(path: Path, feed: str = "bus") -> dict[str, pd.DataFrame]:
    """Load the GTFS tables we need.

    Accepts three layouts, because SEPTA's is not the common one:

      * a directory of .txt files
      * a flat .zip with .txt files at the top level
      * **a .zip containing nested feed zips** — SEPTA's `gtfs_public.zip` holds
        `google_bus.zip` and `google_rail.zip` rather than any .txt at all.

    `feed` selects which nested zip to open when there is more than one. Default
    "bus", since every hypothesis in this project is about the bus network;
    pass "rail" for Regional Rail.
    """
    needed = {
        "stop_times": ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"],
        "trips": ["trip_id", "route_id", "service_id", "direction_id"],
        "routes": ["route_id", "route_short_name", "route_type"],
        "stops": ["stop_id", "stop_name", "stop_lat", "stop_lon"],
    }
    out: dict[str, pd.DataFrame] = {}

    def _read(name: str, opener) -> pd.DataFrame:
        cols = needed[name]
        df = pd.read_csv(opener, dtype=str, low_memory=False)
        missing = [c for c in cols if c not in df.columns]
        if missing:
            raise ValueError(f"{name}.txt missing columns {missing}")
        extra = [c for c in ("shape_dist_traveled",) if c in df.columns]
        return df[cols + extra]

    if path.is_file() and path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if not any(n.endswith("stop_times.txt") for n in names):
                # Nested layout. Pick the inner feed and read it from memory —
                # extracting to a temp dir would work but leaves 20 MB behind on
                # every call.
                inner = [n for n in names if n.endswith(".zip")]
                if not inner:
                    raise FileNotFoundError(
                        f"{path} has no stop_times.txt and no nested feed zip; "
                        f"contents: {names[:10]}"
                    )
                match = [n for n in inner if feed.lower() in n.lower()] or inner
                if len(match) > 1:
                    log.warning("multiple feeds match %r: %s — using %s",
                                feed, match, match[0])
                log.info("nested GTFS: reading %s from %s", match[0], path.name)
                with zf.open(match[0]) as fh:
                    payload = io.BytesIO(fh.read())
                with zipfile.ZipFile(payload) as inner_zf:
                    for name in needed:
                        with inner_zf.open(f"{name}.txt") as f2:
                            out[name] = _read(name, f2)
                log.info("loaded GTFS: %s",
                         ", ".join(f"{k}={len(v):,}" for k, v in out.items()))
                return out

            for name in needed:
                with zf.open(f"{name}.txt") as fh:
                    out[name] = _read(name, fh)
    else:
        for name in needed:
            f = path / f"{name}.txt"
            if not f.exists():
                raise FileNotFoundError(f"{f} not found -- is {path} a GTFS feed?")
            out[name] = _read(name, f)

    log.info("loaded GTFS: %s", ", ".join(f"{k}={len(v):,}" for k, v in out.items()))
    return out


def gtfs_time_to_seconds(s: pd.Series) -> pd.Series:
    """GTFS times run past 24:00:00 for after-midnight trips, so this cannot
    use a normal time parser."""
    if s.empty:
        return pd.Series(dtype="float64", index=s.index)
    parts = s.str.strip().str.split(":", expand=True)
    if parts.shape[1] < 3:
        raise ValueError("unexpected GTFS time format")
    return (
        pd.to_numeric(parts[0], errors="coerce") * 3600
        + pd.to_numeric(parts[1], errors="coerce") * 60
        + pd.to_numeric(parts[2], errors="coerce")
    )


def haversine_mi(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = (np.radians(np.asarray(x, dtype=float)) for x in (lat1, lon1, lat2, lon2))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MI * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def time_period(hour_series: pd.Series) -> pd.Series:
    out = pd.Series("unknown", index=hour_series.index, dtype=object)
    for name, lo, hi in TIME_PERIODS:
        out[(hour_series >= lo) & (hour_series < hi)] = name
    return out


# ------------------------------------------------------- segment building


def build_segments(gtfs: dict[str, pd.DataFrame], bus_only: bool = True) -> pd.DataFrame:
    """One row per (trip, stop-pair): distance, runtime, speed, period."""
    st = gtfs["stop_times"].copy()
    trips = gtfs["trips"]
    stops = gtfs["stops"]
    routes = gtfs["routes"]

    if bus_only:
        # GTFS route_type 3 == bus. Keeps trolleys/rail out of the average.
        bus_routes = routes.loc[routes["route_type"] == "3", "route_id"]
        trips = trips[trips["route_id"].isin(bus_routes)]
        st = st[st["trip_id"].isin(trips["trip_id"])]
        log.info("filtered to bus: %d routes, %d trips", len(bus_routes), len(trips))

    if st.empty:
        log.warning("no stop_times left after filtering -- returning empty frame")
        return pd.DataFrame(
            columns=["trip_id", "from_stop_id", "to_stop_id", "dist_mi",
                     "runtime_s", "mph", "route_id", "route_short_name",
                     "direction_id", "hour", "period"]
        )

    st["stop_sequence"] = pd.to_numeric(st["stop_sequence"], errors="coerce")
    st["arr_s"] = gtfs_time_to_seconds(st["arrival_time"])
    st["dep_s"] = gtfs_time_to_seconds(st["departure_time"])
    st = st.dropna(subset=["stop_sequence", "arr_s", "dep_s"])
    st = st.sort_values(["trip_id", "stop_sequence"])

    stop_xy = stops.set_index("stop_id")[["stop_lat", "stop_lon", "stop_name"]]
    st = st.join(stop_xy, on="stop_id")
    st["stop_lat"] = pd.to_numeric(st["stop_lat"], errors="coerce")
    st["stop_lon"] = pd.to_numeric(st["stop_lon"], errors="coerce")

    g = st.groupby("trip_id", sort=False)
    seg = pd.DataFrame(
        {
            "trip_id": st["trip_id"],
            "from_stop_id": st["stop_id"],
            "to_stop_id": g["stop_id"].shift(-1),
            "from_stop_name": st["stop_name"],
            "to_stop_name": g["stop_name"].shift(-1),
            "from_lat": st["stop_lat"],
            "from_lon": st["stop_lon"],
            "to_lat": g["stop_lat"].shift(-1),
            "to_lon": g["stop_lon"].shift(-1),
            # Runtime is departure -> next arrival, so dwell at the origin stop
            # is excluded. Dwell is a real cost but a different lever
            # (fare policy, all-door boarding) than segment speed.
            "depart_s": st["dep_s"],
            "arrive_s": g["arr_s"].shift(-1),
        }
    ).dropna(subset=["to_stop_id"])

    seg["runtime_s"] = seg["arrive_s"] - seg["depart_s"]
    seg["dist_mi"] = haversine_mi(seg["from_lat"], seg["from_lon"], seg["to_lat"], seg["to_lon"])

    before = len(seg)
    seg = seg[
        (seg["runtime_s"] > 0)
        & (seg["dist_mi"].between(MIN_SEGMENT_MI, MAX_SEGMENT_MI))
    ].copy()
    seg["mph"] = seg["dist_mi"] / (seg["runtime_s"] / 3600.0)
    seg = seg[seg["mph"] <= MAX_PLAUSIBLE_MPH]
    log.info("segments: %d kept of %d (%.1f%% dropped as implausible)",
             len(seg), before, 100 * (1 - len(seg) / max(before, 1)))

    seg = seg.merge(trips[["trip_id", "route_id", "direction_id"]], on="trip_id", how="left")
    seg = seg.merge(routes[["route_id", "route_short_name"]], on="route_id", how="left")
    seg["hour"] = (seg["depart_s"] // 3600).astype(int)
    seg["period"] = time_period(seg["hour"])
    return seg


# ------------------------------------------------------------- analysis


def segment_summary(seg: pd.DataFrame) -> pd.DataFrame:
    """Collapse trips to (route, direction, stop-pair, period).

    `trips_per_day` is the count of scheduled trips traversing this segment,
    which is what turns a slow segment into a large bus-hour cost.
    """
    keys = ["route_id", "route_short_name", "direction_id",
            "from_stop_id", "to_stop_id", "from_stop_name", "to_stop_name", "period"]
    out = (
        seg.groupby(keys, dropna=False)
        .agg(
            trips_per_day=("trip_id", "nunique"),
            dist_mi=("dist_mi", "median"),
            median_runtime_s=("runtime_s", "median"),
            p90_runtime_s=("runtime_s", lambda x: x.quantile(0.90)),
            median_mph=("mph", "median"),
        )
        .reset_index()
    )
    out["bus_hours_per_day"] = out["trips_per_day"] * out["median_runtime_s"] / 3600.0
    # Padding ratio: how much slack the schedule itself carries on this segment.
    # High values flag segments SEPTA already knows are unreliable.
    out["padding_ratio"] = out["p90_runtime_s"] / out["median_runtime_s"]
    return out


def recovery_scenario(
    summary: pd.DataFrame, target_mph: float, service_days: int = 300
) -> tuple[pd.DataFrame, dict]:
    """If every segment slower than `target_mph` were brought up to it, how many
    bus-hours come back?

    `service_days` converts an average weekday to an annual figure. 300 is the
    conventional weekday-equivalent year (255 weekdays plus weekend service
    counted at partial weight); adjust if you want to be precise.
    """
    s = summary.copy()
    s["target_runtime_s"] = s["dist_mi"] / target_mph * 3600.0
    s["savings_s_per_trip"] = (s["median_runtime_s"] - s["target_runtime_s"]).clip(lower=0)
    s["bus_hours_saved_per_day"] = s["savings_s_per_trip"] * s["trips_per_day"] / 3600.0
    s["bus_hours_saved_per_year"] = s["bus_hours_saved_per_day"] * service_days

    total_bh_day = s["bus_hours_per_day"].sum()
    saved_bh_day = s["bus_hours_saved_per_day"].sum()

    # Deliberately unrounded: these get multiplied by cost-per-revenue-hour
    # downstream, and rounding here silently breaks that arithmetic (it also
    # makes annualization non-linear). Round at display time, not in the data.
    stats = {
        "target_mph": target_mph,
        "segments_below_target": int((s["median_mph"] < target_mph).sum()),
        "segments_total": len(s),
        "systemwide_median_mph": float(
            np.average(s["median_mph"], weights=s["trips_per_day"].clip(lower=1))
        ),
        "scheduled_bus_hours_per_day": float(total_bh_day),
        "bus_hours_saved_per_day": float(saved_bh_day),
        "bus_hours_saved_per_year": float(saved_bh_day * service_days),
        "pct_of_scheduled_service": float(100 * saved_bh_day / max(total_bh_day, 1e-9)),
        "service_days_assumed": service_days,
    }
    return s.sort_values("bus_hours_saved_per_year", ascending=False), stats


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--gtfs", type=Path, required=True, help="GTFS directory or .zip")
    p.add_argument("--target-mph", type=float, default=12.0,
                   help="counterfactual speed for slow segments (default 12)")
    p.add_argument("--service-days", type=int, default=300)
    p.add_argument(
        "--cost-per-revenue-hour", type=float, default=None,
        help="NTD operating cost per bus revenue hour (see SOURCES.md #6). "
             "Converts recovered bus-hours to dollars — the form that is directly "
             "comparable to the redesign's own claimed savings.",
    )
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--out", type=Path, default=DERIVED_DIR)
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    gtfs = load_gtfs(args.gtfs)
    seg = build_segments(gtfs)
    summary = segment_summary(seg)
    ranked, stats = recovery_scenario(summary, args.target_mph, args.service_days)

    args.out.mkdir(parents=True, exist_ok=True)
    summary.to_parquet(args.out / "segment_speeds.parquet", index=False)
    ranked.to_parquet(args.out / "speed_recovery.parquet", index=False)

    print("\n=== systemwide ===")
    for k, v in stats.items():
        print(f"  {k:32s} {v:,.2f}" if isinstance(v, float) else f"  {k:32s} {v:,}")

    print(f"\n=== top {args.top} segments by bus-hours recoverable/yr ===")
    cols = ["route_short_name", "period", "from_stop_name", "to_stop_name",
            "dist_mi", "median_mph", "trips_per_day", "bus_hours_saved_per_year"]
    with pd.option_context("display.width", 200, "display.max_colwidth", 28):
        print(ranked[cols].head(args.top).to_string(index=False))

    if args.cost_per_revenue_hour:
        dollars = stats["bus_hours_saved_per_year"] * args.cost_per_revenue_hour
        print(f"\n=== value of recovered service ===")
        print(f"  cost per revenue hour            ${args.cost_per_revenue_hour:,.2f}")
        print(f"  annual value of recovered hours  ${dollars:,.0f}")
        # The redesign's own figure, for the side-by-side that is the whole point.
        ratios = {}
        for label, claim in (("claimed FY25 savings", 27_000_000),
                             ("claimed FY26 savings", 30_000_000)):
            ratios[label] = dollars / claim
            print(f"  vs redesign {label:<20} {ratios[label]:5.2f}x")

        # State what the number actually supports, not what we hoped it would.
        # Asserting the conclusion regardless of the data is the exact failure
        # this project accuses the redesign of.
        best = max(ratios.values())
        if best >= 1.0:
            print("\n  Speed treatment is worth more than the redesign's own claimed")
            print("  savings — the larger lever was scoped out before the study began.")
        elif best >= 0.5:
            print("\n  Speed treatment is the same order of magnitude as the redesign's")
            print("  claimed savings, from a lever the study held fixed. Worth pursuing,")
            print("  but do not overstate it: this is 'comparable', not 'dwarfs'.")
        else:
            print("\n  Speed treatment comes in BELOW the redesign's claimed savings on")
            print("  these assumptions. Check --target-mph and --service-days before")
            print("  drawing a conclusion, and if it holds, say so plainly — the H2")
            print("  argument does not survive in its strong form.")
        print("\n  Scheduled speed is a lower bound (timetables absorb congestion as")
        print("  padding), so the true figure is higher — but do not claim the gap")
        print("  until you have measured it against the RT archive.")
    else:
        print("\nNext: rerun with --cost-per-revenue-hour <NTD figure> to express this")
        print("in dollars, directly comparable to the redesign's claimed savings.")

    print(f"\nwrote {args.out/'segment_speeds.parquet'} and {args.out/'speed_recovery.parquet'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
