"""H8: can the receiving routes actually absorb the displaced riders?

THE GAP THIS FILLS
------------------
A cost-neutral redesign eliminates a route on the reasoning that nearby service
absorbs its riders. That reasoning is about *coverage* — is there another bus
within walking distance — and coverage is a question about geometry. Whether
that bus has room is a question about capacity, and nothing in a
boardings-ranked analysis asks it.

It matters most exactly where it is least visible: at peak, on trunk routes that
are already full.

THE THIRD CIRCULARITY
---------------------
Crowding does not raise boardings. It lowers them.

A full bus passes people by. The rider who could not board is not counted as
demand — they are counted as nothing at all, and the trip they eventually take
on a later bus is counted once. So the metric used to prove a corridor is
well-served gets *suppressed* by the corridor being over-served relative to
capacity. H1 said boardings cannot see suppressed demand on bad routes; this is
the same blindness on good ones.

This is why "riders can use the 9 instead" is not a finding. It is a hypothesis
about a bus that may already be leaving people at the curb.

WHAT THIS COMPUTES
------------------
1. **Receiving routes** — for each eliminated route, which routes serve stops
   within walking distance, weighted by how much of the eliminated route they
   parallel. Geometry only; it does not assume SEPTA's stated diversion paths.
2. **Peak line capacity** — trips per peak hour past the route's busiest stop,
   in its peak direction, on one service kind, x assumed vehicle capacity.
3. **Headroom** — capacity minus current peak load.
4. **Absorption risk** — displaced riders against headroom.

Where displaced demand exceeds headroom, elimination does not relocate service,
it degrades it for riders who never used the eliminated route.

ASSUMPTIONS, STATED PLAINLY
---------------------------
GTFS does not carry vehicle type, so capacity is a flat assumption
(`--bus-capacity`, default 55 = seated plus a realistic standing load for a
40-foot bus; use ~85 if a corridor runs artics). Peak load is approximated from
boardings, which understates true load where riders stay on across the peak
segment. Treat outputs as a ranked list of corridors to examine, not a capacity
study. If the archive has `occupancy_status` populated, use that instead — it
measures the thing directly rather than inferring it.

Usage
-----
    python -m analysis.absorption --gtfs data/raw/gtfs_static
    python -m analysis.absorption --gtfs data/raw/gtfs_static \\
        --ridership data/raw/stop_ridership.csv --bus-capacity 85
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis.speed import build_segments, haversine_mi, load_gtfs  # noqa: E402
from analysis.recovery import normalize_route  # noqa: E402
from config import DERIVED_DIR, NBN_PHASES  # noqa: E402

log = logging.getLogger("absorption")

WALK_MI = 0.25          # a realistic "there's another bus nearby" distance
DEFAULT_CAPACITY = 55   # 40-ft bus, seated + realistic standing
PEAK_HOURS = (7, 9)     # AM peak; rerun with (16,18) for PM


def route_stops(seg: pd.DataFrame) -> pd.DataFrame:
    """Distinct (route, stop, lat, lon) — every stop each route touches."""
    a = seg[["route_short_name", "from_stop_id", "from_lat", "from_lon"]].rename(
        columns={"from_stop_id": "stop_id", "from_lat": "lat", "from_lon": "lon"})
    b = seg[["route_short_name", "to_stop_id", "to_lat", "to_lon"]].rename(
        columns={"to_stop_id": "stop_id", "to_lat": "lat", "to_lon": "lon"})
    out = pd.concat([a, b], ignore_index=True).dropna(subset=["route_short_name"])
    out["route"] = out["route_short_name"].map(normalize_route)
    return out.drop_duplicates(subset=["route", "stop_id"])[
        ["route", "stop_id", "lat", "lon"]]


def find_receiving_routes(
    rstops: pd.DataFrame, eliminated: list[str], walk_mi: float = WALK_MI
) -> pd.DataFrame:
    """Routes with stops within walking distance of an eliminated route's stops.

    `coverage` is the share of the eliminated route's stops that the candidate
    comes near — a route paralleling the whole corridor is a real substitute; one
    that crosses it once is not, even though both look like "nearby service".
    """
    elim = {normalize_route(r) for r in eliminated}
    lost = rstops[rstops["route"].isin(elim)]
    others = rstops[~rstops["route"].isin(elim)]
    if lost.empty or others.empty:
        return pd.DataFrame(columns=["eliminated_route", "receiving_route",
                                     "stops_covered", "stops_total", "coverage"])

    o_lat = others["lat"].to_numpy(float)
    o_lon = others["lon"].to_numpy(float)
    o_route = others["route"].to_numpy()

    rows = []
    for elim_route, grp in lost.groupby("route"):
        near_counts: dict[str, set] = {}
        for stop_id, lat, lon in zip(grp["stop_id"], grp["lat"], grp["lon"]):
            d = haversine_mi(np.full(len(others), lat), np.full(len(others), lon),
                             o_lat, o_lon)
            for r in np.unique(o_route[d <= walk_mi]):
                near_counts.setdefault(r, set()).add(stop_id)
        total = grp["stop_id"].nunique()
        for r, covered in near_counts.items():
            rows.append({
                "eliminated_route": elim_route, "receiving_route": r,
                "stops_covered": len(covered), "stops_total": total,
                "coverage": len(covered) / max(total, 1),
            })
    out = pd.DataFrame(rows)
    return out.sort_values(["eliminated_route", "coverage"], ascending=[True, False])


def peak_supply(seg: pd.DataFrame, capacity: int = DEFAULT_CAPACITY,
                peak: tuple[int, int] = PEAK_HOURS,
                service_kind: str | None = "weekday") -> pd.DataFrame:
    """Line capacity at the peak point: trips/hour past the busiest stop.

    Capacity is a property of a *point on a line in one direction*, not of a
    route. Counting every trip a route runs answers "how much service exists
    somewhere on this route", which is not the question — a rider is left at the
    curb at one stop, in one direction, and what matters there is how many buses
    pass that stop.

    Two poolings have to be undone to get that number, and both inflate it:

    - **Service kinds.** A GTFS feed carries the weekday, Saturday and Sunday
      timetables side by side. Counting 7-9am trips across all three counts
      buses that never run on the same day. Defaults to weekday; pass
      ``service_kind=None`` to pool deliberately.
    - **Directions and stops.** Peak load is directional and concentrated: the
      inbound bus fills approaching the city and empties after. Counting both
      directions over the whole route length roughly doubles it again, and
      counting short-turns as if they served the whole line adds more.

    On SEPTA's feed the two together overstate route 9's AM capacity 5x (36
    trips route-wide versus 7 past its busiest stop, weekday southbound). The
    error runs one way — toward concluding a receiving route has room.
    """
    p = seg[(seg["hour"] >= peak[0]) & (seg["hour"] < peak[1])]
    cols = ["route", "peak_trips", "trips_per_hour", "peak_capacity",
            "peak_direction", "max_load_stop"]
    if service_kind is not None and "service_kind" in p.columns:
        p = p[p["service_kind"] == service_kind]
    elif service_kind is not None:
        log.warning("no service_kind column: weekday/Saturday/Sunday trips are "
                    "pooled, which overstates capacity")
    if p.empty:
        return pd.DataFrame(columns=cols)

    p = p.copy()
    p["route"] = p["route_short_name"].map(normalize_route)
    # A frame without directions is one direction, not zero.
    p["_dir"] = p["direction_id"].astype(str) if "direction_id" in p.columns else "0"

    # Trips passing each (route, direction, stop); the max over stops is the
    # peak load point -- the place where the line is actually full.
    by_stop = (p.groupby(["route", "_dir", "from_stop_id"])["trip_id"]
                .nunique().rename("peak_trips").reset_index())
    idx = by_stop.groupby("route")["peak_trips"].idxmax()
    out = by_stop.loc[idx].rename(
        columns={"_dir": "peak_direction", "from_stop_id": "max_load_stop"})

    hours = max(peak[1] - peak[0], 1)
    out["trips_per_hour"] = out["peak_trips"] / hours
    out["peak_capacity"] = out["trips_per_hour"] * capacity
    return out[cols].reset_index(drop=True)


def absorption_risk(
    receiving: pd.DataFrame, supply: pd.DataFrame,
    load: pd.Series | None = None, displaced: pd.Series | None = None,
) -> pd.DataFrame:
    """Join geometry to capacity and rank corridors by absorption risk.

    `load` and `displaced` are per-route peak-hour riders. Without ridership
    they are unknown, and the output is coverage + capacity only — which still
    ranks candidates, it just cannot say whether they are full.
    """
    df = receiving.merge(supply, left_on="receiving_route", right_on="route",
                         how="left").drop(columns=["route"])
    df["peak_capacity"] = df["peak_capacity"].fillna(0.0)

    if load is None or displaced is None:
        df["headroom"] = pd.NA
        df["absorption_ratio"] = pd.NA
        df["at_risk"] = pd.NA
        return df.sort_values("coverage", ascending=False)

    df["current_peak_load"] = df["receiving_route"].map(load).fillna(0.0)
    df["headroom"] = (df["peak_capacity"] - df["current_peak_load"]).clip(lower=0)
    # Displaced riders are apportioned by how much of the corridor each
    # candidate actually parallels — a route covering 10% of the stops does not
    # inherit 100% of the riders.
    df["displaced_share"] = df["eliminated_route"].map(displaced).fillna(0.0) * df["coverage"]
    # Guard the divide: zero headroom with displaced riders is infinite risk,
    # which is the correct reading, not an error.
    df["absorption_ratio"] = np.where(
        df["headroom"] > 0, df["displaced_share"] / df["headroom"],
        np.where(df["displaced_share"] > 0, np.inf, 0.0),
    )
    df["at_risk"] = df["absorption_ratio"] > 1.0
    return df.sort_values("absorption_ratio", ascending=False)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--gtfs", type=Path, required=True)
    p.add_argument("--phase", default="2026-08", choices=sorted(NBN_PHASES))
    p.add_argument("--ridership", type=Path,
                   help="CSV with route, boardings (peak-hour if available)")
    p.add_argument("--bus-capacity", type=int, default=DEFAULT_CAPACITY)
    p.add_argument("--walk-mi", type=float, default=WALK_MI)
    p.add_argument("--peak", default="7-9", help="peak window, e.g. 7-9 or 16-18")
    p.add_argument("--service-kind", default="weekday",
                   choices=["weekday", "saturday", "sunday", "all"],
                   help="which timetable to count; 'all' pools them and overstates capacity")
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--out", type=Path, default=DERIVED_DIR / "absorption.parquet")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    lo, hi = (int(x) for x in args.peak.split("-"))

    seg = build_segments(load_gtfs(args.gtfs))
    rstops = route_stops(seg)
    eliminated = NBN_PHASES[args.phase]
    log.info("phase %s eliminates: %s", args.phase, ", ".join(eliminated))

    receiving = find_receiving_routes(rstops, eliminated, args.walk_mi)
    kind = None if args.service_kind == "all" else args.service_kind
    supply = peak_supply(seg, args.bus_capacity, (lo, hi), kind)

    load = displaced = None
    if args.ridership:
        rid = pd.read_csv(args.ridership)
        rid["route"] = rid["route"].map(normalize_route)
        totals = rid.groupby("route")["boardings"].sum()
        elim = {normalize_route(r) for r in eliminated}
        load = totals[~totals.index.isin(elim)]
        displaced = totals[totals.index.isin(elim)]

    df = absorption_risk(receiving, supply, load, displaced)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(args.out, index=False)

    print(f"\n=== receiving routes for phase {args.phase} "
          f"(within {args.walk_mi} mi, peak {lo}-{hi}) ===")
    cols = ["eliminated_route", "receiving_route", "coverage",
            "peak_direction", "max_load_stop", "trips_per_hour", "peak_capacity"]
    if load is not None:
        cols += ["current_peak_load", "headroom", "displaced_share",
                 "absorption_ratio", "at_risk"]
    with pd.option_context("display.width", 200):
        print(df[cols].head(args.top).to_string(index=False))

    if load is None:
        print("\nNo ridership supplied — this is coverage and capacity only.")
        print("It ranks which routes inherit each corridor; it cannot yet say")
        print("whether they have room. Add --ridership to close that.")
    else:
        n = int(df["at_risk"].sum())
        print(f"\n{n} route pair(s) where displaced riders exceed peak headroom.")
        if n:
            print("On those corridors, elimination does not relocate service — it")
            print("degrades it for riders who never used the eliminated route, and")
            print("boardings will not show it, because a full bus that passes people")
            print("by records fewer boardings, not more.")

    print(f"\nwrote {args.out}")
    print("\nIf the RT archive has occupancy_status populated, prefer it over this")
    print("inference — it measures crowding directly, before and after the change.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
