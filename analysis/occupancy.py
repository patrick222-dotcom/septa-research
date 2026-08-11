"""H8, measured: what SEPTA's own crowding data can and cannot see.

WHY THIS EXISTS
---------------
`analysis/absorption.py` infers crowding from schedule capacity and boardings.
`occupancy_status` in the GTFS-RT vehicle feed measures it directly, which is
much stronger — it makes the third circularity (a full bus records *fewer*
boardings, so crowding suppresses the metric that would reveal it) testable
rather than argued.

Before leaning on that field, it has to be established what fraction of service
it covers, and whether the uncovered fraction is random. It is not.

WHAT THE FIELD ACTUALLY IS
--------------------------
`occupancy_status` comes from automatic passenger counters, which are fitted to
*vehicles*, not routes. So availability is a property of which bus happened to
be assigned to a run. A vehicle either reports on every message or on none —
this module tests that directly (`vehicle_reporting`), because if it holds, the
missingness is equipment, not transmission, and equipment assignment is
persistent enough to bias a corridor for months.

The consequence for a before/after design: a corridor served by unequipped
vehicles is not "missing some data", it is dark. Averaging over what remains
reports the crowding of the buses that happen to be instrumented, and a bus that
is full is not more likely to be instrumented than one that is empty — but it is
not *less* likely either, so the bias is not conveniently signed. It just has to
be measured and stated.

WHAT THIS COMPUTES
------------------
1. **Fleet coverage** — how many vehicles ever report, and whether reporting is
   all-or-nothing per vehicle.
2. **Route coverage** — the share of each route's reports carrying occupancy,
   and the share of its *trips* with no occupancy at all. Trips matter more than
   rows: a trip with no coverage is an unobserved bus-load.
3. **Crowding** — for trips that do report, the worst occupancy each one
   reaches, and the share of trips reaching standing-room or worse.

Usage
-----
    python -m analysis.occupancy --capture data/derived/peak_20260811.csv
    python -m analysis.occupancy --capture data/derived/peak.csv --route 9
    python -m analysis.occupancy --archive data/raw/rt/vehicle_positions
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DERIVED_DIR  # noqa: E402

log = logging.getLogger("occupancy")

# GTFS-RT OccupancyStatus, in the spec's own order. Ordered because "worse than"
# is the question being asked, and alphabetical order gets it wrong (CRUSHED
# sorts before EMPTY).
OCCUPANCY_ORDER = [
    "EMPTY",
    "MANY_SEATS_AVAILABLE",
    "FEW_SEATS_AVAILABLE",
    "STANDING_ROOM_ONLY",
    "CRUSHED_STANDING_ROOM_ONLY",
    "FULL",
    "NOT_ACCEPTING_PASSENGERS",
]
OCCUPANCY_RANK = {name: i for i, name in enumerate(OCCUPANCY_ORDER)}

# Standing room is where the seated-capacity assumption in absorption.py breaks
# and where riders start being passed by.
CROWDED_FROM = OCCUPANCY_RANK["STANDING_ROOM_ONLY"]


def load_occupancy(path: Path) -> pd.DataFrame:
    """Read a capture CSV or a directory/file of archived parquet.

    Blank and `NO_DATA_AVAILABLE` both mean the same thing for our purposes —
    the feed is not telling us — and both become NA, so no downstream count can
    mistake "not reported" for a load.
    """
    if path.is_dir():
        files = sorted(path.rglob("*.parquet"))
        if not files:
            raise FileNotFoundError(f"no parquet under {path}")
        df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    elif path.suffix == ".parquet":
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)

    for col in ("occupancy_status", "route_id", "vehicle_id", "trip_id"):
        if col not in df.columns:
            raise ValueError(f"{path} has no {col} column")

    # ingest/archive_rt.py stores the raw protobuf enum; scripts/capture_peak.py
    # stores the name. Both have to land on the name, or the archive -- the only
    # copy that spans the cutover -- reads as entirely unknown.
    col = df["occupancy_status"]
    if pd.api.types.is_numeric_dtype(col) or col.dropna().map(
            lambda v: isinstance(v, (int, float))).all():
        codes = pd.to_numeric(col, errors="coerce")
        df["occupancy_status"] = codes.map(
            {i: name for i, name in enumerate(OCCUPANCY_ORDER)}).astype("string")
        unmapped = codes.notna() & df["occupancy_status"].isna()
        if unmapped.any():
            # 7 is NO_DATA_AVAILABLE and 8 NOT_BOARDABLE; neither is a load.
            log.info("%d reports carried an unranked occupancy code (%s), read as "
                     "missing", int(unmapped.sum()),
                     ", ".join(str(int(c)) for c in sorted(codes[unmapped].unique())))
    df["occupancy_status"] = (df["occupancy_status"].astype("string").str.strip()
                              .replace({"": pd.NA, "NO_DATA_AVAILABLE": pd.NA}))
    df["route_id"] = df["route_id"].astype("string").str.strip()
    df["reports_occupancy"] = df["occupancy_status"].notna()

    unknown = set(df["occupancy_status"].dropna().unique()) - set(OCCUPANCY_RANK)
    if unknown:
        log.warning("unranked occupancy values, treated as missing: %s", sorted(unknown))
    df["occupancy_rank"] = df["occupancy_status"].map(OCCUPANCY_RANK)
    return df


def vehicle_reporting(df: pd.DataFrame) -> pd.DataFrame:
    """Per vehicle: how many reports, and what share carried occupancy."""
    out = df.groupby("vehicle_id").agg(
        reports=("reports_occupancy", "size"),
        with_occupancy=("reports_occupancy", "sum"),
    )
    out["share"] = out["with_occupancy"] / out["reports"]
    return out.sort_values("share")


def reporting_is_per_vehicle(veh: pd.DataFrame, min_reports: int = 3) -> dict:
    """Test the all-or-nothing claim: does any vehicle report intermittently?

    Restricted to vehicles with enough reports to distinguish "never" from "not
    yet" — over a short window a single-report vehicle is evidence of nothing.
    A partial vehicle would mean occupancy drops out transiently, which is a
    different (and more recoverable) problem than an unequipped bus.
    """
    seen = veh[veh["reports"] >= min_reports]
    partial = seen[(seen["share"] > 0) & (seen["share"] < 1)]
    return {
        "vehicles": int(len(seen)),
        "always": int((seen["share"] == 1).sum()),
        "never": int((seen["share"] == 0).sum()),
        "partial": int(len(partial)),
        "all_or_nothing": bool(len(seen)) and partial.empty,
    }


def route_coverage(df: pd.DataFrame, min_reports: int = 1) -> pd.DataFrame:
    """Per route: report-level and trip-level occupancy coverage.

    `dark_trips` is the number the before/after design actually cares about —
    a trip nobody counted is a bus-load of riders the analysis cannot see.
    """
    by_trip = df.groupby(["route_id", "trip_id"])["reports_occupancy"].any()
    trips = by_trip.groupby("route_id").agg(trips="size", trips_with_occupancy="sum")

    out = df.groupby("route_id").agg(
        reports=("reports_occupancy", "size"),
        report_coverage=("reports_occupancy", "mean"),
        vehicles=("vehicle_id", "nunique"),
    ).join(trips)
    out["dark_trips"] = out["trips"] - out["trips_with_occupancy"]
    out["trip_coverage"] = out["trips_with_occupancy"] / out["trips"]
    return out[out["reports"] >= min_reports].sort_values("trip_coverage")


def trip_crowding(df: pd.DataFrame) -> pd.DataFrame:
    """Worst occupancy each trip reached, for trips that reported at all.

    The maximum, not the mean: a bus that is crush-loaded for six stops and
    empty for forty is a crowding problem, and averaging over its own run is
    the same mistake as averaging crowding over a day.
    """
    reported = df[df["occupancy_rank"].notna()]
    if reported.empty:
        return pd.DataFrame(columns=["route_id", "trip_id", "vehicle_id",
                                     "worst_rank", "worst_occupancy", "crowded"])
    idx = reported.groupby("trip_id")["occupancy_rank"].idxmax()
    out = reported.loc[idx, ["route_id", "trip_id", "vehicle_id", "occupancy_rank",
                             "occupancy_status"]]
    out = out.rename(columns={"occupancy_rank": "worst_rank",
                              "occupancy_status": "worst_occupancy"})
    out["crowded"] = out["worst_rank"] >= CROWDED_FROM
    return out.sort_values("worst_rank", ascending=False).reset_index(drop=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--capture", type=Path, help="CSV from scripts/capture_peak.py")
    src.add_argument("--archive", type=Path, help="parquet file or directory")
    p.add_argument("--route", help="restrict the crowding table to one route")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--out", type=Path, default=DERIVED_DIR / "occupancy_coverage.csv")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    df = load_occupancy(args.capture or args.archive)
    veh = vehicle_reporting(df)
    shape = reporting_is_per_vehicle(veh)
    cov = route_coverage(df)

    print(f"\n{len(df):,} vehicle reports, {df['trip_id'].nunique():,} trips, "
          f"{df['vehicle_id'].nunique():,} vehicles")
    print(f"occupancy present on {df['reports_occupancy'].mean():.1%} of reports")

    print(f"\n=== fleet ({shape['vehicles']} vehicles with enough reports to judge) ===")
    print(f"always report: {shape['always']}   never: {shape['never']}   "
          f"partial: {shape['partial']}")
    if shape["all_or_nothing"]:
        print("Reporting is all-or-nothing per vehicle: no bus reports "
              "intermittently.\nThat makes this an equipment property (APC "
              "fitted or not), not a\ntransmission gap — so the missing share "
              "follows vehicle assignment and\nis not random across routes.")

    dark = cov[cov["trip_coverage"] == 0]
    print(f"\n=== routes with NO occupancy data at all: {len(dark)} of {len(cov)} ===")
    if len(dark):
        print(", ".join(sorted(dark.index.astype(str))))

    print(f"\n=== lowest trip-level coverage (top {args.top}) ===")
    with pd.option_context("display.width", 200):
        print(cov.head(args.top)[["reports", "vehicles", "trips",
                                  "dark_trips", "trip_coverage"]].to_string())

    crowd = trip_crowding(df if not args.route else df[df["route_id"] == args.route])
    scope = f"route {args.route}" if args.route else "all routes"
    if len(crowd):
        print(f"\n=== worst occupancy per trip, {scope} (top {args.top}) ===")
        print(crowd.head(args.top).to_string(index=False))
        print(f"\n{crowd['crowded'].sum()} of {len(crowd)} reporting trips reached "
              f"standing room or worse ({crowd['crowded'].mean():.1%}).")
    else:
        print(f"\nNo trip on {scope} reported occupancy at all.")

    if args.route:
        r = cov.loc[args.route] if args.route in cov.index else None
        if r is not None and r["dark_trips"]:
            print(f"{int(r['dark_trips'])} of {int(r['trips'])} trips on route "
                  f"{args.route} reported no occupancy, so their loads are "
                  f"unmeasured\nand the percentage above is a share of the "
                  f"instrumented buses only.")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    cov.to_csv(args.out)
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
