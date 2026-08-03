"""Validate the unmet-demand pipeline on a toy city with known geometry.

The router is the risky part: a bug that silently returns None everywhere would
make the whole city look unserved and the finding would be garbage. So we build
a small network where the correct answers are hand-checkable.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.speed import load_gtfs  # noqa: E402
from analysis.unmet_demand import (  # noqa: E402
    CarRouter,
    GTFSHeuristicRouter,
    generate_od_pairs,
    score_pairs,
    summarize,
)

LAT0, LON0 = 39.95, -75.17


def _toy_gtfs(tmp: Path) -> Path:
    """Two perpendicular bus routes crossing at a shared transfer stop.

        Route A: A0 A1 X A2 A3   (west->east along a latitude)
        Route B: B0 B1 X B2 B3   (south->north along a longitude)

    So A0->A3 is direct, and A0->B3 needs exactly one transfer at X.
    """
    d = tmp / "gtfs"
    d.mkdir(parents=True, exist_ok=True)

    stops = []
    for i, off in enumerate([-0.04, -0.02, 0.02, 0.04]):
        stops.append({"stop_id": f"A{i}", "stop_name": f"A{i}",
                      "stop_lat": LAT0, "stop_lon": LON0 + off})
    for i, off in enumerate([-0.04, -0.02, 0.02, 0.04]):
        stops.append({"stop_id": f"B{i}", "stop_name": f"B{i}",
                      "stop_lat": LAT0 + off, "stop_lon": LON0})
    stops.append({"stop_id": "X", "stop_name": "Transfer", "stop_lat": LAT0, "stop_lon": LON0})

    routes = [
        {"route_id": "RA", "route_short_name": "A", "route_type": "3"},
        {"route_id": "RB", "route_short_name": "B", "route_type": "3"},
    ]
    order = {"RA": ["A0", "A1", "X", "A2", "A3"], "RB": ["B0", "B1", "X", "B2", "B3"]}

    trips, stop_times = [], []
    for route_id, seq in order.items():
        for t in range(24):  # every 30 min over a 12h window
            tid = f"{route_id}-{t}"
            trips.append({"trip_id": tid, "route_id": route_id,
                          "service_id": "wk", "direction_id": "0"})
            sec = 7 * 3600 + t * 1800
            for i, stop_id in enumerate(seq):
                stop_times.append({
                    "trip_id": tid,
                    "arrival_time": f"{sec//3600:02d}:{(sec%3600)//60:02d}:{sec%60:02d}",
                    "departure_time": f"{sec//3600:02d}:{(sec%3600)//60:02d}:{sec%60:02d}",
                    "stop_id": stop_id, "stop_sequence": str(i + 1),
                })
                sec += 240  # 4 min between stops

    for name, rows in [("stops", stops), ("routes", routes),
                       ("trips", trips), ("stop_times", stop_times)]:
        pd.DataFrame(rows).to_csv(d / f"{name}.txt", index=False)
    return d


@pytest.fixture(scope="module")
def router(tmp_path_factory):
    feed = _toy_gtfs(tmp_path_factory.mktemp("toy"))
    return GTFSHeuristicRouter(load_gtfs(feed))


def test_direct_trip_is_found_and_priced(router):
    """A0 -> A3: 4 stops apart on route A, 4 min each = 16 min ride,
    plus ~15 min average wait on a 30-min headway."""
    t = router.travel_time_min(LAT0, LON0 - 0.04, LAT0, LON0 + 0.04)
    assert t is not None, "a direct route between two of its own stops must be found"
    assert 25 < t < 40, f"expected ~31 min (16 ride + 15 wait), got {t:.1f}"


def test_one_transfer_trip_is_found(router):
    """A0 -> B3 has no single route; only the transfer at X connects them."""
    t = router.travel_time_min(LAT0, LON0 - 0.04, LAT0 + 0.04, LON0)
    assert t is not None, "the one-transfer path via X was not found"
    # 8 min to X + 15 wait + 5 penalty + 15 wait + 8 min onward ~= 51
    assert 40 < t < 65, f"expected ~51 min, got {t:.1f}"


def test_transfer_costs_more_than_direct(router):
    """Same crow-flies distance; the transfer trip must price higher."""
    direct = router.travel_time_min(LAT0, LON0 - 0.04, LAT0, LON0 + 0.04)
    transfer = router.travel_time_min(LAT0, LON0 - 0.04, LAT0 + 0.04, LON0)
    assert transfer > direct


def test_unreachable_origin_returns_none(router):
    """Far outside the network there is no stop within walking distance."""
    assert router.travel_time_min(40.5, -76.5, LAT0, LON0) is None


def test_wrong_direction_is_not_a_valid_ride(router):
    """A3 -> A0 runs against the coded direction; with only one direction in
    the feed the router must not invent a reverse trip."""
    assert router.travel_time_min(LAT0, LON0 + 0.04, LAT0, LON0 - 0.04) is None


def test_car_router_monotonic_in_distance():
    car = CarRouter()
    near = car.travel_time_min(LAT0, LON0, LAT0, LON0 + 0.01)
    far = car.travel_time_min(LAT0, LON0, LAT0, LON0 + 0.10)
    assert far > near > 0


# ------------------------------------------------------------- OD pairs


def _toy_block_groups(n: int = 12) -> pd.DataFrame:
    rng = np.random.default_rng(3)
    return pd.DataFrame({
        "geoid": [f"BG{i:03d}" for i in range(n)],
        "lat": LAT0 + rng.uniform(-0.05, 0.05, n),
        "lon": LON0 + rng.uniform(-0.05, 0.05, n),
        "population": rng.integers(200, 3000, n),
        "jobs": rng.integers(50, 5000, n),
        "zero_car_households": rng.integers(0, 400, n),
    })


def test_od_pairs_exclude_self_and_rank_by_demand():
    bg = _toy_block_groups(12)
    pairs = generate_od_pairs(bg, top_n=40)
    assert len(pairs) == 40
    assert (pairs["o_geoid"] != pairs["d_geoid"]).all()
    assert pairs["expected_demand"].is_monotonic_decreasing


def test_od_pairs_requires_expected_columns():
    with pytest.raises(ValueError, match="missing columns"):
        generate_od_pairs(_toy_block_groups().drop(columns=["jobs"]), top_n=5)


def test_gravity_prefers_big_job_centers():
    """Two identical-distance destinations; the one with more jobs must rank
    higher. Guards against an inverted term in the gravity model."""
    bg = pd.DataFrame({
        "geoid": ["O", "SMALL", "BIG"],
        "lat": [LAT0, LAT0 + 0.02, LAT0 - 0.02],
        "lon": [LON0, LON0, LON0],
        "population": [5000, 10, 10],
        "jobs": [0, 100, 10_000],
        "zero_car_households": [500, 0, 0],
    })
    pairs = generate_od_pairs(bg, top_n=10)
    from_o = pairs[pairs["o_geoid"] == "O"].set_index("d_geoid")
    assert from_o.loc["BIG", "expected_demand"] > from_o.loc["SMALL", "expected_demand"]


# -------------------------------------------------------------- scoring


class _StubTransit:
    """Fixed transit time, so scoring can be tested independent of routing."""

    def __init__(self, minutes): self.minutes = minutes

    def travel_time_min(self, *a, **k): return self.minutes


def test_no_transit_path_scores_as_infinite_not_dropped():
    """The whole point is finding unserved pairs -- they must not vanish."""
    pairs = generate_od_pairs(_toy_block_groups(8), top_n=10)
    scored = score_pairs(pairs, _StubTransit(None), CarRouter())
    assert scored["no_transit_path"].all()
    assert np.isinf(scored["competitiveness"]).all()
    assert len(scored) == 10
    assert scored["is_unusable"].all()


def test_faster_transit_scores_as_competitive():
    pairs = generate_od_pairs(_toy_block_groups(8), top_n=10)
    scored = score_pairs(pairs, _StubTransit(5.0), CarRouter())
    assert not scored["is_uncompetitive"].any()
    assert (scored["unmet_need"] == 0).all()


def test_unmet_need_rises_with_zero_car_households():
    """Two identical pairs differing only in car-free households: the one with
    more captive riders must rank higher."""
    base = dict(o_lat=LAT0, o_lon=LON0, d_lat=LAT0 + 0.05, d_lon=LON0,
                dist_mi=3.5, expected_demand=1000.0)
    pairs = pd.DataFrame([
        {"o_geoid": "LOW", "d_geoid": "D", **base, "o_zero_car_households": 10.0},
        {"o_geoid": "HIGH", "d_geoid": "D", **base, "o_zero_car_households": 900.0},
    ])
    scored = score_pairs(pairs, _StubTransit(90.0), CarRouter())
    need = scored.set_index("o_geoid")["unmet_need"]
    assert need["HIGH"] > need["LOW"]
    assert scored.iloc[0]["o_geoid"] == "HIGH", "should be sorted by unmet need"


def test_summary_reports_coverage():
    pairs = generate_od_pairs(_toy_block_groups(8), top_n=10)
    s = summarize(score_pairs(pairs, _StubTransit(None), CarRouter()))
    assert s["pairs_scored"] == 10
    assert s["no_transit_path"] == 10
    assert s["pct_unusable"] == 100.0
