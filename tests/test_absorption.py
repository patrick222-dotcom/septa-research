"""Validate receiving-route detection and absorption risk on a known geometry.

Built so the right answers are obvious by construction: one route parallels the
eliminated corridor closely, one merely crosses it, one is far away.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.absorption import (  # noqa: E402
    absorption_risk,
    find_receiving_routes,
    peak_supply,
    route_stops,
)

LAT0, LON0 = 39.95, -75.17
# ~0.0029 deg latitude is ~0.2 mi — inside the 0.25 mi walk threshold.
NEAR = 0.0029
FAR = 0.05


def _rstops() -> pd.DataFrame:
    """Route 62 runs east-west. 'PARA' shadows it one block north (a real
    substitute). 'CROSS' touches one stop. 'FAR' is nowhere near."""
    rows = []
    for i in range(5):
        lon = LON0 + i * 0.01
        rows.append({"route": "62", "stop_id": f"E{i}", "lat": LAT0, "lon": lon})
        rows.append({"route": "PARA", "stop_id": f"P{i}", "lat": LAT0 + NEAR, "lon": lon})
    rows.append({"route": "CROSS", "stop_id": "C0", "lat": LAT0 + NEAR, "lon": LON0 + 0.02})
    rows.append({"route": "FAR", "stop_id": "F0", "lat": LAT0 + FAR, "lon": LON0})
    return pd.DataFrame(rows)


def test_parallel_route_has_full_coverage():
    r = find_receiving_routes(_rstops(), ["62"])
    para = r[r["receiving_route"] == "PARA"].iloc[0]
    assert para["coverage"] == 1.0
    assert para["stops_covered"] == 5


def test_crossing_route_scores_low_coverage():
    """A route that touches the corridor once is not a substitute for it, even
    though both count as 'nearby service'."""
    r = find_receiving_routes(_rstops(), ["62"]).set_index("receiving_route")
    assert r.loc["CROSS", "coverage"] == pytest.approx(0.2, abs=0.01)
    assert r.loc["PARA", "coverage"] > r.loc["CROSS", "coverage"]


def test_distant_route_is_excluded():
    r = find_receiving_routes(_rstops(), ["62"])
    assert "FAR" not in set(r["receiving_route"])


def test_eliminated_route_is_not_its_own_receiver():
    r = find_receiving_routes(_rstops(), ["62"])
    assert "62" not in set(r["receiving_route"])


def test_no_candidates_returns_empty_frame():
    only = pd.DataFrame([{"route": "62", "stop_id": "E0", "lat": LAT0, "lon": LON0}])
    r = find_receiving_routes(only, ["62"])
    assert r.empty and "coverage" in r.columns


# ------------------------------------------------------------- capacity


def _seg(trips_per_route: dict[str, int], stops: tuple[str, ...] = ("A", "B"),
         direction: str = "0", service_kind: str = "weekday") -> pd.DataFrame:
    """Every trip runs the whole way, so each stop sees the same count."""
    rows = []
    for route, n in trips_per_route.items():
        for t in range(n):
            trip_id = f"{route}-{service_kind}-{direction}-{t}"
            for stop in stops:
                rows.append({"route_short_name": route, "trip_id": trip_id,
                             "hour": 8, "from_stop_id": stop, "to_stop_id": "END",
                             "direction_id": direction, "service_kind": service_kind})
    # A trip outside the peak window that must not be counted.
    rows.append({"route_short_name": "PARA", "trip_id": "PARA-night", "hour": 23,
                 "from_stop_id": "A", "to_stop_id": "END",
                 "direction_id": direction, "service_kind": service_kind})
    return pd.DataFrame(rows)


def test_peak_supply_counts_only_peak_trips():
    s = peak_supply(_seg({"PARA": 20}), capacity=50, peak=(7, 9)).set_index("route")
    assert s.loc["PARA", "peak_trips"] == 20      # the 23:00 trip excluded
    assert s.loc["PARA", "trips_per_hour"] == 10  # over a 2-hour window
    assert s.loc["PARA", "peak_capacity"] == 500


def test_peak_supply_empty_window():
    assert peak_supply(_seg({"PARA": 5}), peak=(3, 4)).empty


def test_weekend_timetables_do_not_add_to_weekday_capacity():
    """The feed carries all three timetables at once. Buses that never run on
    the same day must not be summed into one day's capacity."""
    weekday = _seg({"PARA": 20}, service_kind="weekday")
    weekend = pd.concat([weekday,
                         _seg({"PARA": 12}, service_kind="saturday"),
                         _seg({"PARA": 8}, service_kind="sunday")], ignore_index=True)
    only = peak_supply(weekday, capacity=50).set_index("route")
    both = peak_supply(weekend, capacity=50).set_index("route")
    assert both.loc["PARA", "peak_trips"] == only.loc["PARA", "peak_trips"] == 20
    # Pooling on purpose is allowed, and is visibly a different number.
    pooled = peak_supply(weekend, capacity=50, service_kind=None).set_index("route")
    assert pooled.loc["PARA", "peak_trips"] == 40


def test_capacity_is_directional():
    """A rider is left behind in one direction. The other direction's buses are
    not capacity that rider can use."""
    both = pd.concat([_seg({"PARA": 20}, direction="0"),
                      _seg({"PARA": 18}, direction="1")], ignore_index=True)
    s = peak_supply(both, capacity=50).set_index("route")
    assert s.loc["PARA", "peak_trips"] == 20          # not 38
    assert s.loc["PARA", "peak_direction"] == "0"     # the busier one


def test_capacity_is_measured_at_the_max_load_point():
    """Short-turns serve part of the line. Counting them route-wide credits the
    outer end with service that never reaches it."""
    full = _seg({"PARA": 6}, stops=("OUTER", "MID", "INNER"))
    short = _seg({"SHORT": 10}, stops=("MID", "INNER"))
    short["route_short_name"] = "PARA"
    short["trip_id"] = "PARA-short-" + short["trip_id"]
    s = peak_supply(pd.concat([full, short], ignore_index=True),
                    capacity=50).set_index("route")
    # 16 trips exist on the route; only the inner segment ever sees all 16.
    assert s.loc["PARA", "peak_trips"] == 16
    assert s.loc["PARA", "max_load_stop"] in {"MID", "INNER"}


def test_missing_service_kind_column_warns_rather_than_silently_pooling(caplog):
    seg = _seg({"PARA": 4}).drop(columns=["service_kind"])
    with caplog.at_level("WARNING"):
        s = peak_supply(seg, capacity=50).set_index("route")
    assert s.loc["PARA", "peak_trips"] == 4
    assert "service_kind" in caplog.text


# ----------------------------------------------------------- absorption


def test_risk_flagged_when_displaced_exceeds_headroom():
    receiving = find_receiving_routes(_rstops(), ["62"])
    supply = peak_supply(_seg({"PARA": 20, "CROSS": 20}), capacity=50)
    # PARA already carries 480 of its 500 capacity: 20 spare seats.
    load = pd.Series({"PARA": 480.0, "CROSS": 100.0})
    displaced = pd.Series({"62": 200.0})

    df = absorption_risk(receiving, supply, load, displaced).set_index("receiving_route")
    para = df.loc["PARA"]
    assert para["headroom"] == pytest.approx(20.0)
    assert para["displaced_share"] == pytest.approx(200.0)  # coverage 1.0
    assert para["absorption_ratio"] == pytest.approx(10.0)
    assert bool(para["at_risk"])


def test_displaced_riders_are_apportioned_by_coverage():
    """A route paralleling 20% of the corridor should not inherit all its
    riders — otherwise every incidental crossing looks catastrophic."""
    receiving = find_receiving_routes(_rstops(), ["62"])
    supply = peak_supply(_seg({"PARA": 20, "CROSS": 20}), capacity=50)
    df = absorption_risk(receiving, supply,
                         pd.Series({"PARA": 0.0, "CROSS": 0.0}),
                         pd.Series({"62": 100.0})).set_index("receiving_route")
    assert df.loc["PARA", "displaced_share"] == pytest.approx(100.0)
    assert df.loc["CROSS", "displaced_share"] == pytest.approx(20.0)


def test_spare_capacity_is_not_flagged():
    receiving = find_receiving_routes(_rstops(), ["62"])
    supply = peak_supply(_seg({"PARA": 20, "CROSS": 20}), capacity=50)
    df = absorption_risk(receiving, supply,
                         pd.Series({"PARA": 50.0, "CROSS": 50.0}),
                         pd.Series({"62": 100.0})).set_index("receiving_route")
    assert not bool(df.loc["PARA", "at_risk"])
    assert df.loc["PARA", "absorption_ratio"] < 1


def test_zero_headroom_is_infinite_risk_not_a_crash():
    """A route already at capacity is the whole point of the analysis; a divide
    by zero must read as infinite risk, not an error or a silent NaN."""
    receiving = find_receiving_routes(_rstops(), ["62"])
    supply = peak_supply(_seg({"PARA": 20}), capacity=50)
    df = absorption_risk(receiving, supply,
                         pd.Series({"PARA": 500.0}),
                         pd.Series({"62": 10.0})).set_index("receiving_route")
    assert df.loc["PARA", "headroom"] == 0
    assert np.isinf(df.loc["PARA", "absorption_ratio"])
    assert bool(df.loc["PARA", "at_risk"])


def test_without_ridership_output_is_coverage_only():
    """It must not silently invent a risk number when load is unknown."""
    receiving = find_receiving_routes(_rstops(), ["62"])
    supply = peak_supply(_seg({"PARA": 20, "CROSS": 20}), capacity=50)
    df = absorption_risk(receiving, supply)
    assert df["absorption_ratio"].isna().all()
    assert df["coverage"].notna().all()


def test_route_stops_dedupes_and_normalizes():
    seg = pd.DataFrame([
        {"route_short_name": 62, "from_stop_id": "A", "from_lat": LAT0,
         "from_lon": LON0, "to_stop_id": "B", "to_lat": LAT0, "to_lon": LON0 + 0.01},
        {"route_short_name": 62, "from_stop_id": "A", "from_lat": LAT0,
         "from_lon": LON0, "to_stop_id": "B", "to_lat": LAT0, "to_lon": LON0 + 0.01},
    ])
    rs = route_stops(seg)
    assert set(rs["route"]) == {"62"}          # int normalized to str
    assert len(rs) == 2                        # A and B, deduped across rows
