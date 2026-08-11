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

# A GTFS feed holds a weekday, a Saturday and a Sunday timetable side by side.
# Counting trips across all three and calling the result "trips per day" then
# multiplying by a single service-day count annualizes weekend service as though
# it ran every day. SEPTA's feed is 11,913 weekday / 8,511 Saturday / 7,004
# Sunday bus trips, so that error is worth roughly 2x on the headline.
#
# 365 = 261 weekdays - 10 holidays running Sunday service (251), + 52 Saturdays,
# + 52 Sundays + those 10 holidays (62).
ANNUAL_SERVICE_DAYS = {"weekday": 251, "saturday": 52, "sunday": 62}

# Buses that exist because a rail line is closed or being replaced: the NHSL
# shuttle, the Route 101/102 trolley buses, and the overnight subway OWL buses.
# They are route_type 3 and so pass a naive bus filter, but they are not part of
# the bus network the redesign touches and their scheduled runtimes are set by
# rail connections and layover, not by traffic. Left in, SEPTA's NHSL shuttle
# alone takes five of the top twenty slow segments.
RAIL_SUBSTITUTION_RE = r"_(?:BUS|OWL)$"

# shape_dist_traveled has no mandated unit. SEPTA publishes kilometres, which
# looks close enough to miles to pass unnoticed and would inflate every distance
# by 1.61x. Detected rather than assumed -- see _segment_distance.
DIST_UNITS = {"miles": 1.0, "kilometres": 1.609344, "feet": 5280.0, "metres": 1609.344}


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
    # calendar.txt is what separates weekday from weekend service, which is the
    # difference between an annual figure and a number roughly 2x too big. It is
    # optional only so that feeds without it (and the synthetic test fixtures)
    # still load -- recovery_scenario warns loudly when it is missing.
    optional = {
        "calendar": ["service_id", "monday", "tuesday", "wednesday", "thursday",
                     "friday", "saturday", "sunday"],
        # Service defined only here is an exception (added service on specific
        # dates), not a recurring timetable. SEPTA's runs a median of 2 dates a
        # year, so annualizing it as weekday service overstates it ~126x.
        "calendar_dates": ["service_id", "date", "exception_type"],
    }
    out: dict[str, pd.DataFrame] = {}

    def _read(name: str, opener) -> pd.DataFrame:
        cols = (needed | optional)[name]
        df = pd.read_csv(opener, dtype=str, low_memory=False)
        missing = [c for c in cols if c not in df.columns]
        if missing:
            raise ValueError(f"{name}.txt missing columns {missing}")
        extra = [c for c in ("shape_dist_traveled", "route_long_name") if c in df.columns]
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
                    inner_names = set(inner_zf.namelist())
                    for name in needed:
                        with inner_zf.open(f"{name}.txt") as f2:
                            out[name] = _read(name, f2)
                    for name in optional:
                        if f"{name}.txt" in inner_names:
                            with inner_zf.open(f"{name}.txt") as f2:
                                out[name] = _read(name, f2)
                log.info("loaded GTFS: %s",
                         ", ".join(f"{k}={len(v):,}" for k, v in out.items()))
                return out

            for name in needed:
                with zf.open(f"{name}.txt") as fh:
                    out[name] = _read(name, fh)
            for name in optional:
                if f"{name}.txt" in set(names):
                    with zf.open(f"{name}.txt") as fh:
                        out[name] = _read(name, fh)
    else:
        for name in needed:
            f = path / f"{name}.txt"
            if not f.exists():
                raise FileNotFoundError(f"{f} not found -- is {path} a GTFS feed?")
            out[name] = _read(name, f)
        for name in optional:
            f = path / f"{name}.txt"
            if f.exists():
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


def service_kinds(calendar: pd.DataFrame) -> pd.DataFrame:
    """Map each service_id to 'weekday', 'saturday' or 'sunday'.

    Classified by which days the pattern actually runs rather than by service_id
    numbering, which is agency-specific. A pattern covering both weekdays and a
    weekend day counts as weekday -- it is the dominant term.
    """
    days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    c = calendar.copy()
    for d in days:
        c[d] = pd.to_numeric(c[d], errors="coerce").fillna(0).astype(int)

    weekday = c[["monday", "tuesday", "wednesday", "thursday", "friday"]].sum(axis=1) > 0
    kind = pd.Series(pd.NA, index=c.index, dtype=object)
    kind[c["sunday"] == 1] = "sunday"
    kind[c["saturday"] == 1] = "saturday"
    kind[weekday] = "weekday"
    return pd.DataFrame({"service_id": c["service_id"], "service_kind": kind})


def service_annual_days(
    calendar: pd.DataFrame | None, calendar_dates: pd.DataFrame | None
) -> pd.DataFrame:
    """service_id -> (service_kind, annual_days).

    Regular patterns from calendar.txt annualize via ANNUAL_SERVICE_DAYS. Service
    that appears *only* in calendar_dates.txt is an exception -- extra buses laid
    on for specific dates -- so it annualizes at the number of dates it actually
    runs. Treating those as a weekday timetable is a ~126x overstatement on
    SEPTA's feed.
    """
    frames = []
    if calendar is not None and len(calendar):
        k = service_kinds(calendar)
        k["annual_days"] = k["service_kind"].map(ANNUAL_SERVICE_DAYS).astype(float)
        frames.append(k)

    known = set(frames[0]["service_id"]) if frames else set()
    if calendar_dates is not None and len(calendar_dates):
        cd = calendar_dates[~calendar_dates["service_id"].isin(known)]
        added = cd[cd["exception_type"].astype(str) == "1"]
        if len(added):
            days = added.groupby("service_id")["date"].nunique()
            frames.append(pd.DataFrame({
                "service_id": days.index,
                "service_kind": "exception",
                "annual_days": days.to_numpy(dtype=float),
            }))
            log.info("%d exception-only service_ids run a median of %.0f date(s); "
                     "annualized at their true date count",
                     len(days), float(days.median()))

    if not frames:
        return pd.DataFrame(columns=["service_id", "service_kind", "annual_days"])
    return pd.concat(frames, ignore_index=True)


def _segment_distance(shape_delta: pd.Series, hav_mi: pd.Series) -> tuple[pd.Series, str]:
    """Prefer distance along the route shape; fall back to straight line.

    shape_dist_traveled carries no mandated unit, so the unit is inferred from
    the ratio to straight-line distance: whichever divisor puts circuity in a
    physically possible band wins. Adjacent stops sit on the same street, so
    real circuity is barely above 1.0 -- SEPTA's is 1.004. Guessing wrong here
    is a silent 1.61x on every distance, so an ambiguous ratio falls back to
    haversine rather than picking a winner.
    """
    usable = shape_delta.notna() & (shape_delta > 0) & (hav_mi > 0.05)
    if usable.sum() < 100:
        log.info("shape_dist_traveled unusable (%d rows); using haversine", int(usable.sum()))
        return hav_mi, "haversine"

    ratio = float((shape_delta[usable] / hav_mi[usable]).median())
    fits = {u: ratio / f for u, f in DIST_UNITS.items() if 1.0 <= ratio / f <= 1.30}
    if len(fits) != 1:
        log.warning("shape_dist_traveled units ambiguous (ratio %.4f, candidates %s); "
                    "using haversine", ratio, sorted(fits) or "none")
        return hav_mi, "haversine"

    unit = next(iter(fits))
    log.info("shape_dist_traveled is in %s (ratio %.4f -> circuity %.4f)",
             unit, ratio, fits[unit])
    miles = shape_delta / DIST_UNITS[unit]
    return miles.where(miles > 0, hav_mi), f"shape_dist_traveled ({unit})"


# ------------------------------------------------------- segment building


def build_segments(
    gtfs: dict[str, pd.DataFrame],
    bus_only: bool = True,
    include_rail_substitution: bool = False,
) -> pd.DataFrame:
    """One row per (trip, stop-pair): distance, runtime, speed, period, service kind."""
    st = gtfs["stop_times"].copy()
    trips = gtfs["trips"]
    stops = gtfs["stops"]
    routes = gtfs["routes"]

    if bus_only:
        # GTFS route_type 3 == bus. Keeps trolleys/rail out of the average.
        bus = routes[routes["route_type"] == "3"]
        if not include_rail_substitution:
            sub = bus["route_id"].str.contains(RAIL_SUBSTITUTION_RE, case=False, na=False)
            if sub.any():
                log.info("excluding %d rail-substitution bus routes: %s", int(sub.sum()),
                         ", ".join(sorted(bus.loc[sub, "route_id"])))
            bus = bus[~sub]
        bus_routes = bus["route_id"]
        trips = trips[trips["route_id"].isin(bus_routes)]
        st = st[st["trip_id"].isin(trips["trip_id"])]
        log.info("filtered to bus: %d routes, %d trips", len(bus_routes), len(trips))

    if st.empty:
        log.warning("no stop_times left after filtering -- returning empty frame")
        return pd.DataFrame(
            columns=["trip_id", "from_stop_id", "to_stop_id", "dist_mi",
                     "runtime_s", "mph", "route_id", "route_short_name",
                     "direction_id", "hour", "period", "service_kind"]
        )

    st["stop_sequence"] = pd.to_numeric(st["stop_sequence"], errors="coerce")
    st["arr_s"] = gtfs_time_to_seconds(st["arrival_time"])
    st["dep_s"] = gtfs_time_to_seconds(st["departure_time"])
    st["sdt"] = (pd.to_numeric(st["shape_dist_traveled"], errors="coerce")
                 if "shape_dist_traveled" in st.columns else np.nan)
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
            "shape_delta": g["sdt"].shift(-1) - st["sdt"],
        }
    ).dropna(subset=["to_stop_id"])

    seg["runtime_s"] = seg["arrive_s"] - seg["depart_s"]
    hav = pd.Series(
        haversine_mi(seg["from_lat"], seg["from_lon"], seg["to_lat"], seg["to_lon"]),
        index=seg.index,
    )
    seg["dist_mi"], dist_source = _segment_distance(seg["shape_delta"], hav)
    seg["hav_mi"] = hav
    log.info("segment distance from %s", dist_source)

    before = len(seg)
    seg = seg[
        (seg["runtime_s"] > 0)
        & (seg["dist_mi"].between(MIN_SEGMENT_MI, MAX_SEGMENT_MI))
    ].copy()
    seg["mph"] = seg["dist_mi"] / (seg["runtime_s"] / 3600.0)
    seg = seg[seg["mph"] <= MAX_PLAUSIBLE_MPH]
    log.info("segments: %d kept of %d (%.1f%% dropped as implausible)",
             len(seg), before, 100 * (1 - len(seg) / max(before, 1)))

    seg = seg.merge(trips[["trip_id", "route_id", "direction_id", "service_id"]],
                    on="trip_id", how="left")
    seg = seg.merge(routes[["route_id", "route_short_name"]], on="route_id", how="left")

    # Which timetable each trip belongs to, and how many days a year it runs.
    # Without either calendar file every trip is "unknown" and recovery_scenario
    # falls back to a flat service-day count.
    sched = service_annual_days(gtfs.get("calendar"), gtfs.get("calendar_dates"))
    if len(sched):
        seg = seg.merge(sched, on="service_id", how="left")
        seg["service_kind"] = seg["service_kind"].fillna("unknown")
        log.info("segments by service kind: %s", seg["service_kind"].value_counts().to_dict())
        n_unknown = int((seg["service_kind"] == "unknown").sum())
        if n_unknown:
            log.warning("%d segments have a service_id in neither calendar file; "
                        "annualized at the weekday rate", n_unknown)
        seg["annual_days"] = seg["annual_days"].fillna(ANNUAL_SERVICE_DAYS["weekday"])
    else:
        log.warning("no calendar.txt: weekday and weekend trips cannot be separated, "
                    "so annual figures will be overstated. See recovery_scenario.")
        seg["service_kind"] = "unknown"
        seg["annual_days"] = np.nan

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
            "from_stop_id", "to_stop_id", "from_stop_name", "to_stop_name", "period",
            # Kept separate so weekday and weekend service annualize at their own
            # rates. Collapsing them is the single largest error in this module's
            # history: it inflated the H2 headline by about 2x.
            "service_kind", "annual_days"]
    keys = [k for k in keys if k in seg.columns]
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
    summary: pd.DataFrame,
    target_mph: float,
    service_days: int = 300,
    min_segment_mi: float = 0.0,
) -> tuple[pd.DataFrame, dict]:
    """If every segment slower than `target_mph` were brought up to it, how many
    bus-hours come back?

    Annualization uses ANNUAL_SERVICE_DAYS per service kind (251 weekday / 52
    Saturday / 62 Sunday+holiday) whenever `segment_summary` carried a real
    service_kind through. `service_days` is the fallback for feeds with no
    calendar.txt, and it is a flat multiplier -- correct only if every trip in
    the summary runs on the same kind of day.

    `min_segment_mi` drops segments too short to be a speed problem. A 300 ft
    hop's runtime is signal cycle and acceleration, not cruise speed, so
    "bring it up to 12 mph" is not an achievable treatment there. This is the
    largest remaining judgment call in H2 -- see the sensitivity table in main().
    """
    s = summary.copy()
    if min_segment_mi > 0:
        s = s[s["dist_mi"] >= min_segment_mi].copy()

    if "annual_days" in s.columns and s["annual_days"].notna().any():
        s["annual_days"] = s["annual_days"].fillna(float(ANNUAL_SERVICE_DAYS["weekday"]))
        basis = "per service kind (%s) + exception service at its true date count" % (
            ANNUAL_SERVICE_DAYS,
        )
    else:
        s["annual_days"] = float(service_days)
        basis = f"flat {service_days} service days (no calendar.txt)"

    s["target_runtime_s"] = s["dist_mi"] / target_mph * 3600.0
    s["savings_s_per_trip"] = (s["median_runtime_s"] - s["target_runtime_s"]).clip(lower=0)
    s["bus_hours_saved_per_day"] = s["savings_s_per_trip"] * s["trips_per_day"] / 3600.0
    s["bus_hours_saved_per_year"] = s["bus_hours_saved_per_day"] * s["annual_days"]
    s["scheduled_bus_hours_per_year"] = s["bus_hours_per_day"] * s["annual_days"]

    total_bh_day = s["bus_hours_per_day"].sum()
    saved_bh_day = s["bus_hours_saved_per_day"].sum()

    # Deliberately unrounded: these get multiplied by cost-per-revenue-hour
    # downstream, and rounding here silently breaks that arithmetic (it also
    # makes annualization non-linear). Round at display time, not in the data.
    saved_bh_year = float(s["bus_hours_saved_per_year"].sum())
    sched_bh_year = float(s["scheduled_bus_hours_per_year"].sum())
    # A min_segment_mi above the longest segment leaves nothing to average, and
    # np.average raises an opaque ZeroDivisionError on empty weights.
    mean_mph = (
        float(np.average(s["median_mph"], weights=s["trips_per_day"].clip(lower=1)))
        if len(s) else float("nan")
    )
    stats = {
        "target_mph": target_mph,
        "min_segment_mi": min_segment_mi,
        "segments_below_target": int((s["median_mph"] < target_mph).sum()),
        "segments_total": len(s),
        "systemwide_median_mph": mean_mph,
        "scheduled_bus_hours_per_day": float(total_bh_day),
        "bus_hours_saved_per_day": float(saved_bh_day),
        "scheduled_bus_hours_per_year": sched_bh_year,
        "bus_hours_saved_per_year": saved_bh_year,
        # Annual ratio, not the per-"day" one: the daily figures pool service
        # kinds and so are not a coherent day of service on their own.
        "pct_of_scheduled_service": float(100 * saved_bh_year / max(sched_bh_year, 1e-9)),
        "annualization": basis,
    }
    return s.sort_values("bus_hours_saved_per_year", ascending=False), stats


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--gtfs", type=Path, required=True, help="GTFS directory or .zip")
    p.add_argument("--target-mph", type=float, default=12.0,
                   help="counterfactual speed for slow segments (default 12)")
    p.add_argument("--service-days", type=int, default=300,
                   help="fallback annualization for feeds with no calendar.txt; "
                        "ignored when service kinds are known")
    p.add_argument("--min-segment-mi", type=float, default=0.10,
                   help="ignore segments shorter than this (default 0.10 mi). Below "
                        "roughly 500 ft, runtime is signal and dwell rather than "
                        "speed, so a target-speed counterfactual is not achievable.")
    p.add_argument("--include-rail-substitution", action="store_true",
                   help="include NHSL/trolley replacement and subway OWL buses, "
                        "which are route_type 3 but not part of the bus network")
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
    seg = build_segments(gtfs, include_rail_substitution=args.include_rail_substitution)
    summary = segment_summary(seg)
    ranked, stats = recovery_scenario(
        summary, args.target_mph, args.service_days, args.min_segment_mi
    )

    args.out.mkdir(parents=True, exist_ok=True)
    summary.to_parquet(args.out / "segment_speeds.parquet", index=False)
    ranked.to_parquet(args.out / "speed_recovery.parquet", index=False)

    print("\n=== systemwide ===")
    for k, v in stats.items():
        if isinstance(v, float):
            print(f"  {k:32s} {v:,.2f}")
        elif isinstance(v, int):
            print(f"  {k:32s} {v:,}")
        else:
            print(f"  {k:32s} {v}")

    # The headline moves by an order of magnitude across defensible values of
    # these two knobs. Printing one number without this table would overstate
    # how settled H2 is, which is the criticism this project makes of the study.
    print("\n=== sensitivity: annual bus-hours recoverable ===")
    targets = sorted({10.0, 12.0, 14.0, args.target_mph})
    print(f"  {'min segment':>12} " + "".join(f"{t:>14.0f} mph" for t in targets))
    for m in sorted({0.02, 0.05, 0.10, 0.25, args.min_segment_mi}):
        row = f"  {m:>10.2f} mi "
        for t in targets:
            _, sv = recovery_scenario(summary, t, args.service_days, m)
            mark = "*" if (t == args.target_mph and m == args.min_segment_mi) else " "
            row += f"{sv['bus_hours_saved_per_year']:>17,.0f}{mark}"
        print(row)
    print("  * = the headline above")

    print(f"\n=== top {args.top} segments by bus-hours recoverable/yr ===")
    cols = ["route_short_name", "service_kind", "period", "from_stop_name", "to_stop_name",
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
