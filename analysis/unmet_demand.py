"""H6: the trips people want that transit cannot serve.

THE PROBLEM WITH ASKING SEPTA'S DATA WHAT PEOPLE WANT
-----------------------------------------------------
Boardings, APC counts, farebox -- every dataset the redesign used can only
observe trips that *happened on a bus*. A trip someone made by car, or by Uber,
or did not make at all because the bus would have taken 70 minutes, leaves no
trace anywhere in SEPTA's measurement universe. The agency is structurally
blind to its own non-customers, and a ridership-maximizing model built on that
data optimizes for the people it already has.

WHY NOT JUST USE SEARCH DATA
----------------------------
The intuitive fix is to find what people *search* for -- Google/Apple/Transit
trip-planner queries would be near-perfect revealed intent. That data is not
obtainable (see SOURCES.md, "Demand-side"). Google Trends is metro-level and
far too coarse; the trip-planner query logs are not published by anyone, and
scraping Maps at scale violates the ToS and gets blocked.

THE BETTER MOVE: GENERATE THE SURFACE INSTEAD OF SAMPLING IT
------------------------------------------------------------
You do not need to observe queries to know which trips are badly served. You
can enumerate the plausible trips directly -- a gravity model over block groups
weighted by population and jobs gives you where trips *want* to go -- and then
compute, for each one, how long it takes by transit versus by car.

    competitiveness = transit_travel_time / car_travel_time

Above roughly 2.0 riders with a car choose the car; above ~3.0 transit is not a
real option for anyone who has any alternative. Weight the badly-served pairs
by how many households at the origin have *no* car, and you have a ranked map
of unmet need -- trips people must be making somehow, that transit is failing.

This is strictly better than query data for the purpose:
  - complete rather than sampled, so no selection bias toward app users
  - reproducible by anyone, with no ToS or paywall exposure
  - it prices the *counterfactual*, which is the exact quantity SEPTA's
    boardings-based model cannot compute

WHAT THIS IS NOT
----------------
Not a forecast, and not a substitute for a real routing engine. The bundled
router is a screening heuristic that considers direct and one-transfer trips
only. For anything you intend to publish, swap in r5 or OpenTripPlanner via the
`Router` protocol -- `R5Router` is a documented stub for that. Use this to find
the interesting 200 OD pairs, then route those properly.

Usage
-----
    python -m analysis.unmet_demand --gtfs data/raw/gtfs_static \\
        --block-groups data/derived/block_groups.parquet --top 30
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis.speed import gtfs_time_to_seconds, haversine_mi, load_gtfs  # noqa: E402
from config import DERIVED_DIR  # noqa: E402

log = logging.getLogger("unmet_demand")

WALK_MPH = 3.0
MAX_WALK_MI = 0.5          # ~10 min; beyond this most riders won't
TRANSFER_PENALTY_MIN = 5.0  # the fixed hassle cost, on top of waiting
CAR_DETOUR_FACTOR = 1.35    # straight line -> street distance, urban grid
CAR_MPH_DEFAULT = 22.0      # door-to-door incl. parking, dense city average

# Competitiveness thresholds. Transit trips slower than ~2x driving lose anyone
# with a choice; past 3x they are not a serious option at all.
RATIO_UNCOMPETITIVE = 2.0
RATIO_UNUSABLE = 3.0


class Router(Protocol):
    """Anything that can price an OD pair in minutes.

    Implement this to swap in r5/OTP without touching the scoring code.
    Return None when no path exists.
    """

    def travel_time_min(
        self, o_lat: float, o_lon: float, d_lat: float, d_lon: float, depart_s: int
    ) -> float | None: ...


@dataclass
class CarRouter:
    """Straight-line distance inflated by a detour factor.

    Crude, but car travel time varies far less across a city than transit does,
    so most of the signal in the ratio comes from the transit side. Swap in
    OSRM if you want defensible absolute numbers.
    """

    mph: float = CAR_MPH_DEFAULT
    detour: float = CAR_DETOUR_FACTOR

    def travel_time_min(self, o_lat, o_lon, d_lat, d_lon, depart_s=0) -> float:
        miles = float(haversine_mi([o_lat], [o_lon], [d_lat], [d_lon])[0]) * self.detour
        # 2 min fixed: parking, walking to/from the car.
        return miles / self.mph * 60.0 + 2.0


class R5Router:
    """Stub adapter for r5py. Not implemented -- documents the seam.

    Install r5py + an OSM extract, then fill this in. Everything downstream
    works unchanged because it only depends on the Router protocol.
    """

    def travel_time_min(self, o_lat, o_lon, d_lat, d_lon, depart_s):  # pragma: no cover
        raise NotImplementedError(
            "Install r5py and implement this adapter for publication-grade routing. "
            "GTFSHeuristicRouter is for screening only."
        )


class GTFSHeuristicRouter:
    """Direct and one-transfer transit times, estimated from GTFS alone.

    The estimate is:
        walk to stop + headway/2 wait + in-vehicle + (transfer penalty +
        headway/2) if transferring + walk from stop

    Deliberately transparent rather than accurate. Known simplifications, all
    of which bias *toward* transit and therefore make this a conservative
    screen -- a pair this router calls uncompetitive really is:
      - at most one transfer (real trips needing two are worse than modeled)
      - average wait = headway/2 assumes riders arrive randomly and buses run
        on time; with real bunching the wait is worse
      - no reliability buffer, though riders budget for the bad day, not the
        median one
    """

    def __init__(self, gtfs: dict[str, pd.DataFrame], period: tuple[int, int] = (7, 19)):
        self.stops = self._prep_stops(gtfs["stops"])
        self.segments, self.headways = self._prep_network(gtfs, period)
        # route_id -> {stop_id: cumulative seconds from route start}
        self._route_stop_time = self._build_route_index()
        log.info(
            "router ready: %d stops, %d routes, %d route-stop entries",
            len(self.stops), len(self.headways), sum(len(v) for v in self._route_stop_time.values()),
        )

    @staticmethod
    def _prep_stops(stops: pd.DataFrame) -> pd.DataFrame:
        s = stops.copy()
        s["stop_lat"] = pd.to_numeric(s["stop_lat"], errors="coerce")
        s["stop_lon"] = pd.to_numeric(s["stop_lon"], errors="coerce")
        return s.dropna(subset=["stop_lat", "stop_lon"]).set_index("stop_id")

    @staticmethod
    def _prep_network(gtfs, period) -> tuple[pd.DataFrame, dict[str, float]]:
        st = gtfs["stop_times"].copy()
        trips = gtfs["trips"]
        routes = gtfs["routes"]

        bus = routes.loc[routes["route_type"] == "3", "route_id"]
        trips = trips[trips["route_id"].isin(bus)]
        st = st[st["trip_id"].isin(trips["trip_id"])].copy()

        st["arr_s"] = gtfs_time_to_seconds(st["arrival_time"])
        st["stop_sequence"] = pd.to_numeric(st["stop_sequence"], errors="coerce")
        st = st.dropna(subset=["arr_s", "stop_sequence"])
        st = st.merge(trips[["trip_id", "route_id"]], on="trip_id", how="left")

        lo, hi = period[0] * 3600, period[1] * 3600
        window = st[(st["arr_s"] >= lo) & (st["arr_s"] < hi)]

        # Headway per route: span divided by trips, from first-stop departures.
        firsts = window.sort_values("stop_sequence").groupby("trip_id").first()
        headways: dict[str, float] = {}
        for route_id, grp in firsts.groupby("route_id"):
            n = len(grp)
            span_min = (hi - lo) / 60.0
            # A route with one trip in the window is effectively unusable;
            # cap so it doesn't produce an infinite wait that breaks arithmetic.
            headways[route_id] = min(span_min / n, 120.0) if n else 120.0
        return window, headways

    def _build_route_index(self) -> dict[str, dict[str, float]]:
        """Median seconds-from-route-start for each stop on each route."""
        seg = self.segments.copy()
        start = seg.groupby("trip_id")["arr_s"].transform("min")
        seg["offset_s"] = seg["arr_s"] - start
        med = seg.groupby(["route_id", "stop_id"])["offset_s"].median()
        out: dict[str, dict[str, float]] = {}
        for (route_id, stop_id), val in med.items():
            out.setdefault(route_id, {})[stop_id] = float(val)
        return out

    def _nearby_stops(self, lat: float, lon: float) -> pd.DataFrame:
        d = haversine_mi(
            np.full(len(self.stops), lat), np.full(len(self.stops), lon),
            self.stops["stop_lat"].to_numpy(), self.stops["stop_lon"].to_numpy(),
        )
        near = self.stops.assign(dist_mi=d)
        return near[near["dist_mi"] <= MAX_WALK_MI].nsmallest(8, "dist_mi")

    def travel_time_min(self, o_lat, o_lon, d_lat, d_lon, depart_s=8 * 3600) -> float | None:
        origins = self._nearby_stops(o_lat, o_lon)
        dests = self._nearby_stops(d_lat, d_lon)
        if origins.empty or dests.empty:
            return None

        o_routes = {s: self._routes_at(s) for s in origins.index}
        d_routes = {s: self._routes_at(s) for s in dests.index}
        best: float | None = None

        for o_stop, o_row in origins.iterrows():
            walk_o = o_row["dist_mi"] / WALK_MPH * 60
            for d_stop, d_row in dests.iterrows():
                walk_d = d_row["dist_mi"] / WALK_MPH * 60

                # --- direct: a route serving both, in the right order ---
                for route_id in o_routes[o_stop] & d_routes[d_stop]:
                    idx = self._route_stop_time[route_id]
                    ride = idx[d_stop] - idx[o_stop]
                    if ride <= 0:
                        continue  # wrong direction along the route
                    t = walk_o + self.headways[route_id] / 2 + ride / 60 + walk_d
                    best = t if best is None else min(best, t)

                # --- one transfer, at a stop shared by both routes ---
                for r1 in o_routes[o_stop]:
                    for r2 in d_routes[d_stop]:
                        if r1 == r2:
                            continue
                        t = self._one_transfer(r1, r2, o_stop, d_stop)
                        if t is not None:
                            total = walk_o + t + walk_d
                            best = total if best is None else min(best, total)
        return best

    def _routes_at(self, stop_id: str) -> set[str]:
        return {r for r, stops in self._route_stop_time.items() if stop_id in stops}

    def _one_transfer(self, r1: str, r2: str, o_stop: str, d_stop: str) -> float | None:
        i1, i2 = self._route_stop_time[r1], self._route_stop_time[r2]
        shared = set(i1) & set(i2)
        if not shared:
            return None
        best = None
        for x in shared:
            leg1 = i1[x] - i1[o_stop]
            leg2 = i2[d_stop] - i2[x]
            if leg1 <= 0 or leg2 <= 0:
                continue
            t = (
                self.headways[r1] / 2 + leg1 / 60
                + TRANSFER_PENALTY_MIN + self.headways[r2] / 2 + leg2 / 60
            )
            best = t if best is None else min(best, t)
        return best


# ------------------------------------------------------------ OD pairs


def generate_od_pairs(block_groups: pd.DataFrame, top_n: int = 2000) -> pd.DataFrame:
    """Gravity model: trip demand ~ origin population x destination jobs / distance^2.

    Requires columns: geoid, lat, lon, population, jobs, zero_car_households.
    Returns the top_n pairs by expected demand -- the trips a city this shape
    should be generating, independent of whether transit serves them.
    """
    required = {"geoid", "lat", "lon", "population", "jobs", "zero_car_households"}
    missing = required - set(block_groups.columns)
    if missing:
        raise ValueError(f"block_groups missing columns: {sorted(missing)}")

    bg = block_groups.reset_index(drop=True)
    n = len(bg)
    if n < 2:
        raise ValueError("need at least 2 block groups")

    lat, lon = bg["lat"].to_numpy(float), bg["lon"].to_numpy(float)
    pop = bg["population"].to_numpy(float)
    jobs = bg["jobs"].to_numpy(float)

    oi, di = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
    oi, di = oi.ravel(), di.ravel()
    keep = oi != di
    oi, di = oi[keep], di[keep]

    dist = haversine_mi(lat[oi], lon[oi], lat[di], lon[di])
    # Floor the distance so adjacent block groups don't dominate via 1/d^2,
    # and drop pairs too far for a bus trip to be the realistic mode.
    dist = np.maximum(dist, 0.25)
    demand = pop[oi] * jobs[di] / dist**2
    within = dist <= 15.0

    out = pd.DataFrame(
        {
            "o_geoid": bg["geoid"].to_numpy()[oi], "d_geoid": bg["geoid"].to_numpy()[di],
            "o_lat": lat[oi], "o_lon": lon[oi], "d_lat": lat[di], "d_lon": lon[di],
            "o_zero_car_households": bg["zero_car_households"].to_numpy(float)[oi],
            "dist_mi": dist, "expected_demand": demand,
        }
    )[within]
    return out.nlargest(top_n, "expected_demand").reset_index(drop=True)


def score_pairs(
    pairs: pd.DataFrame, transit: Router, car: Router, depart_s: int = 8 * 3600
) -> pd.DataFrame:
    """Price every pair by both modes and rank the failures by unmet need."""
    out = pairs.copy()
    t_times, c_times = [], []
    for r in out.itertuples(index=False):
        t_times.append(transit.travel_time_min(r.o_lat, r.o_lon, r.d_lat, r.d_lon, depart_s))
        c_times.append(car.travel_time_min(r.o_lat, r.o_lon, r.d_lat, r.d_lon, depart_s))

    # Coerce explicitly: an all-None transit column would otherwise stay object
    # dtype and silently break every downstream float op -- and "no path
    # anywhere" is a real result, not a degenerate case to ignore.
    out["transit_min"] = pd.to_numeric(pd.Series(t_times, index=out.index), errors="coerce")
    out["car_min"] = pd.to_numeric(pd.Series(c_times, index=out.index), errors="coerce")
    # No transit path at all is the worst outcome, not a missing value --
    # dropping these would hide exactly the gaps we're looking for.
    out["no_transit_path"] = out["transit_min"].isna()
    out["competitiveness"] = out["transit_min"] / out["car_min"]
    out.loc[out["no_transit_path"], "competitiveness"] = np.inf

    out["is_uncompetitive"] = out["competitiveness"] > RATIO_UNCOMPETITIVE
    out["is_unusable"] = out["competitiveness"] > RATIO_UNUSABLE

    # Unmet need weights the gap by people who cannot simply drive instead.
    # Capped so a handful of no-path pairs don't swamp the ranking.
    excess = np.minimum(out["competitiveness"].to_numpy(float), 5.0) - 1.0
    out["unmet_need"] = (
        np.clip(excess, 0, None)
        * out["expected_demand"]
        * (1 + out["o_zero_car_households"])
    )
    return out.sort_values("unmet_need", ascending=False)


def summarize(scored: pd.DataFrame) -> dict:
    finite = scored.loc[np.isfinite(scored["competitiveness"]), "competitiveness"]
    return {
        "pairs_scored": len(scored),
        "no_transit_path": int(scored["no_transit_path"].sum()),
        "pct_uncompetitive": float(100 * scored["is_uncompetitive"].mean()),
        "pct_unusable": float(100 * scored["is_unusable"].mean()),
        "median_competitiveness": float(finite.median()) if len(finite) else float("nan"),
        "demand_weighted_competitiveness": (
            float(np.average(finite, weights=scored.loc[finite.index, "expected_demand"]))
            if len(finite) else float("nan")
        ),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--gtfs", type=Path, required=True)
    p.add_argument("--block-groups", type=Path, required=True,
                   help="parquet: geoid, lat, lon, population, jobs, zero_car_households")
    p.add_argument("--pairs", type=int, default=2000)
    p.add_argument("--depart-hour", type=float, default=8.0,
                   help="rerun at 23 and 5 -- off-peak is where the gaps are")
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--out", type=Path, default=DERIVED_DIR / "unmet_demand.parquet")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    bg = pd.read_parquet(args.block_groups)
    pairs = generate_od_pairs(bg, top_n=args.pairs)
    log.info("generated %d OD pairs", len(pairs))

    router = GTFSHeuristicRouter(load_gtfs(args.gtfs))
    scored = score_pairs(pairs, router, CarRouter(), int(args.depart_hour * 3600))
    scored.to_parquet(args.out, index=False)

    print(f"\n=== unmet demand @ {args.depart_hour:g}:00 ===")
    for k, v in summarize(scored).items():
        print(f"  {k:34s} {v:,.2f}" if isinstance(v, float) else f"  {k:34s} {v:,}")

    cols = ["o_geoid", "d_geoid", "dist_mi", "transit_min", "car_min",
            "competitiveness", "unmet_need"]
    print(f"\n=== top {args.top} underserved OD pairs ===")
    print(scored[cols].head(args.top).to_string(index=False))
    print(f"\nwrote {args.out}")
    print("\nRerun at --depart-hour 23 and 5. If the gap widens off-peak, that is "
          "the equity finding the peak-hour analyses could not see.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
