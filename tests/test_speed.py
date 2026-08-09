"""Validate the speed pipeline against a synthetic GTFS feed with known answers.

The point is not coverage, it's that the arithmetic is checkable: we build a
feed where we know the true speeds and bus-hour totals, then assert the module
recovers them.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.speed import (  # noqa: E402
    build_segments,
    gtfs_time_to_seconds,
    haversine_mi,
    load_gtfs,
    recovery_scenario,
    segment_summary,
)

# 0.01 degrees of latitude is ~0.69 mi; longitude spacing avoids that coincidence.
LAT0, LON0 = 39.9526, -75.1652


def _mk_feed(tmp: Path, n_trips: int = 4) -> Path:
    """Route 'X': 3 stops in a line, 4 trips/day.

    Segment A->B is deliberately slow, B->C is fast, so the ranking has a
    known correct order.
    """
    d = tmp / "gtfs"
    d.mkdir(parents=True, exist_ok=True)

    stops = pd.DataFrame(
        {
            "stop_id": ["A", "B", "C"],
            "stop_name": ["Alpha", "Bravo", "Charlie"],
            "stop_lat": [LAT0, LAT0 + 0.02, LAT0 + 0.04],
            "stop_lon": [LON0, LON0, LON0],
        }
    )
    routes = pd.DataFrame(
        {"route_id": ["R1"], "route_short_name": ["X"], "route_type": ["3"]}
    )
    trips = pd.DataFrame(
        {
            "trip_id": [f"t{i}" for i in range(n_trips)],
            "route_id": ["R1"] * n_trips,
            "service_id": ["wk"] * n_trips,
            "direction_id": ["0"] * n_trips,
        }
    )

    rows = []
    for i in range(n_trips):
        base_h = 7 + i  # spread across periods
        # A->B takes 10 min (slow), B->C takes 4 min (fast)
        times = [(0, 0), (10, 10), (14, 14)]
        for seq, (arr_m, dep_m) in enumerate(times):
            rows.append(
                {
                    "trip_id": f"t{i}",
                    "arrival_time": f"{base_h:02d}:{arr_m:02d}:00",
                    "departure_time": f"{base_h:02d}:{dep_m:02d}:00",
                    "stop_id": ["A", "B", "C"][seq],
                    "stop_sequence": str(seq + 1),
                }
            )
    stop_times = pd.DataFrame(rows)

    for name, df in [("stops", stops), ("routes", routes),
                     ("trips", trips), ("stop_times", stop_times)]:
        df.to_csv(d / f"{name}.txt", index=False)
    return d


def test_gtfs_time_handles_past_midnight():
    s = pd.Series(["00:00:00", "12:30:15", "25:10:00"])
    got = gtfs_time_to_seconds(s)
    assert list(got) == [0, 45015, 90600]


def test_haversine_known_distance():
    # 1 degree of latitude is ~69.1 miles.
    d = haversine_mi([0.0], [0.0], [1.0], [0.0])
    assert d[0] == pytest.approx(69.1, abs=0.3)


def test_segments_have_expected_speeds(tmp_path):
    feed = _mk_feed(tmp_path)
    seg = build_segments(load_gtfs(feed))

    # 2 segments x 4 trips
    assert len(seg) == 8
    assert set(seg["from_stop_id"]) == {"A", "B"}

    ab = seg[seg["from_stop_id"] == "A"]
    bc = seg[seg["from_stop_id"] == "B"]

    # 0.02 deg lat ~= 1.382 mi. A->B in 10 min => ~8.3 mph; B->C in 4 min => ~20.7 mph.
    assert ab["mph"].median() == pytest.approx(8.3, abs=0.3)
    assert bc["mph"].median() == pytest.approx(20.7, abs=0.6)
    # .values: the two slices carry different index labels, so compare positionally.
    assert (bc["mph"].values > ab["mph"].values).all()


def test_summary_bus_hours(tmp_path):
    seg = build_segments(load_gtfs(_mk_feed(tmp_path, n_trips=4)))
    summ = segment_summary(seg)

    # Total scheduled bus-hours/day = 4 trips * 14 min = 56 min = 0.9333 h
    assert summ["bus_hours_per_day"].sum() == pytest.approx(56 / 60, rel=1e-6)
    assert summ["trips_per_day"].sum() == 8  # 2 segments x 4 trips


def test_recovery_only_credits_slow_segments(tmp_path):
    seg = build_segments(load_gtfs(_mk_feed(tmp_path, n_trips=4)))
    summ = segment_summary(seg)

    # Target between the two speeds: only A->B should yield savings.
    ranked, stats = recovery_scenario(summ, target_mph=12.0, service_days=100)
    # Trips depart at 07,08,09,10 -> am_peak (7,8) and midday (9,10): 2 periods,
    # so A->B collapses to 2 summary rows, not 4.
    assert stats["segments_below_target"] == 2
    slow = ranked[ranked["from_stop_id"] == "A"]
    fast = ranked[ranked["from_stop_id"] == "B"]
    assert (slow["bus_hours_saved_per_day"] > 0).all()
    assert (fast["bus_hours_saved_per_day"] == 0).all()

    # A->B: 1.382 mi at 12 mph = 6.91 min vs 10 min scheduled => ~3.09 min/trip.
    per_trip_min = slow["savings_s_per_trip"].median() / 60
    assert per_trip_min == pytest.approx(3.09, abs=0.15)

    # A target below every observed speed must recover nothing.
    _, none = recovery_scenario(summ, target_mph=1.0, service_days=100)
    assert none["bus_hours_saved_per_day"] == 0


def test_annualization_is_linear(tmp_path):
    summ = segment_summary(build_segments(load_gtfs(_mk_feed(tmp_path))))
    _, a = recovery_scenario(summ, 12.0, service_days=100)
    _, b = recovery_scenario(summ, 12.0, service_days=300)
    assert b["bus_hours_saved_per_year"] == pytest.approx(3 * a["bus_hours_saved_per_year"], rel=1e-6)


def test_non_bus_routes_excluded(tmp_path):
    feed = _mk_feed(tmp_path)
    # Flip the route to trolley (route_type 0); bus filter should empty it out.
    r = pd.read_csv(feed / "routes.txt", dtype=str)
    r["route_type"] = "0"
    r.to_csv(feed / "routes.txt", index=False)
    assert build_segments(load_gtfs(feed)).empty


def test_load_gtfs_handles_septa_nested_zip(tmp_path):
    """SEPTA's gtfs_public.zip contains google_bus.zip and google_rail.zip with
    no .txt at the top level. Every GTFS-based hypothesis breaks without this."""
    import io, zipfile
    feed = _mk_feed(tmp_path)

    def inner(route_type: str) -> bytes:
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            for f in feed.glob("*.txt"):
                data = f.read_text()
                if f.name == "routes.txt":
                    data = data.replace(",3\n", f",{route_type}\n")
                z.writestr(f.name, data)
        return b.getvalue()

    nested = tmp_path / "gtfs_public.zip"
    with zipfile.ZipFile(nested, "w") as z:
        z.writestr("google_bus.zip", inner("3"))
        z.writestr("google_rail.zip", inner("2"))

    bus = load_gtfs(nested)                       # defaults to bus
    assert set(bus["routes"]["route_type"]) == {"3"}
    assert not build_segments(bus).empty

    rail = load_gtfs(nested, feed="rail")
    assert set(rail["routes"]["route_type"]) == {"2"}


def test_load_gtfs_nested_without_any_feed_raises_clearly(tmp_path):
    import zipfile
    bad = tmp_path / "empty.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("readme.md", "not a feed")
    with pytest.raises(FileNotFoundError, match="nested feed zip"):
        load_gtfs(bad)
