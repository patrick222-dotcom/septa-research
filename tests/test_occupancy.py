"""Validate the occupancy-coverage measurements on planted ground truth.

The failure this file exists to prevent is the quiet one: treating a bus that
reported nothing as a bus that was empty. Every count here is built so that
mistake changes a number.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.occupancy import (  # noqa: E402
    OCCUPANCY_RANK,
    load_occupancy,
    reporting_is_per_vehicle,
    route_coverage,
    trip_crowding,
    vehicle_reporting,
)


def _rows(spec) -> pd.DataFrame:
    """spec: (route, trip, vehicle, [occupancy or None per report])."""
    rows = []
    for route, trip, vehicle, occs in spec:
        for occ in occs:
            rows.append({"route_id": route, "trip_id": trip, "vehicle_id": vehicle,
                         "occupancy_status": "" if occ is None else occ})
    return pd.DataFrame(rows)


def _write(tmp_path: Path, spec, name="cap.csv") -> Path:
    path = tmp_path / name
    _rows(spec).to_csv(path, index=False)
    return path


# --------------------------------------------------------------- loading


def test_blank_and_no_data_are_both_missing(tmp_path):
    """`NO_DATA_AVAILABLE` is the feed saying it does not know. Ranking it as a
    load would put a phantom empty bus in every average."""
    df = load_occupancy(_write(tmp_path, [
        ("9", "t1", "v1", ["EMPTY", "", "NO_DATA_AVAILABLE"]),
    ]))
    assert df["reports_occupancy"].tolist() == [True, False, False]
    assert df["occupancy_rank"].notna().sum() == 1


def test_unknown_status_is_treated_as_missing_and_warned(tmp_path, caplog):
    df_path = _write(tmp_path, [("9", "t1", "v1", ["EMPTY", "SOMETHING_NEW"])])
    with caplog.at_level("WARNING"):
        df = load_occupancy(df_path)
    assert "SOMETHING_NEW" in caplog.text
    assert df["occupancy_rank"].notna().sum() == 1


def test_archive_enum_codes_decode_to_the_same_names(tmp_path):
    """The archiver stores the raw protobuf enum and the capture script stores
    the name. The archive is the only copy that spans the cutover, so reading it
    as a column of meaningless integers would lose the whole before period."""
    path = tmp_path / "archive.csv"
    pd.DataFrame({
        "route_id": ["9"] * 4, "trip_id": ["t"] * 4, "vehicle_id": ["v"] * 4,
        # EMPTY, STANDING_ROOM_ONLY, NO_DATA_AVAILABLE, absent
        "occupancy_status": [0, 3, 7, None],
    }).to_csv(path, index=False)
    df = load_occupancy(path)
    assert df["occupancy_status"].tolist()[:2] == ["EMPTY", "STANDING_ROOM_ONLY"]
    assert df["reports_occupancy"].tolist() == [True, True, False, False]
    assert trip_crowding(df).iloc[0]["worst_occupancy"] == "STANDING_ROOM_ONLY"


def test_missing_column_is_an_error_not_an_empty_result(tmp_path):
    path = tmp_path / "bad.csv"
    pd.DataFrame({"route_id": ["9"], "trip_id": ["t"], "vehicle_id": ["v"]}).to_csv(
        path, index=False)
    with pytest.raises(ValueError, match="occupancy_status"):
        load_occupancy(path)


# ----------------------------------------------------------- fleet shape


def test_reporting_shape_is_all_or_nothing_when_no_vehicle_is_partial(tmp_path):
    df = load_occupancy(_write(tmp_path, [
        ("9", "t1", "equipped", ["EMPTY"] * 4),
        ("9", "t2", "unequipped", [None] * 4),
    ]))
    shape = reporting_is_per_vehicle(vehicle_reporting(df))
    assert shape == {"vehicles": 2, "always": 1, "never": 1, "partial": 0,
                     "all_or_nothing": True}


def test_an_intermittent_vehicle_breaks_the_all_or_nothing_claim(tmp_path):
    """If reporting drops in and out on one bus, the missingness is a
    transmission gap and not fixed equipment — a different diagnosis."""
    df = load_occupancy(_write(tmp_path, [
        ("9", "t1", "equipped", ["EMPTY"] * 4),
        ("9", "t2", "flaky", ["EMPTY", None, "EMPTY", None]),
    ]))
    shape = reporting_is_per_vehicle(vehicle_reporting(df))
    assert shape["partial"] == 1 and not shape["all_or_nothing"]


def test_thinly_observed_vehicles_do_not_count_as_never_reporting(tmp_path):
    """One report is not evidence a bus is unequipped; over a short window most
    of the fleet would qualify."""
    df = load_occupancy(_write(tmp_path, [
        ("9", "t1", "equipped", ["EMPTY"] * 4),
        ("9", "t2", "barely_seen", [None]),
    ]))
    shape = reporting_is_per_vehicle(vehicle_reporting(df), min_reports=3)
    assert shape["vehicles"] == 1 and shape["never"] == 0


# -------------------------------------------------------- route coverage


def test_dark_trips_are_counted_per_trip_not_per_report(tmp_path):
    """A chatty instrumented bus must not paper over a silent one: the unit of
    the loss is a bus-load of riders, not a row."""
    df = load_occupancy(_write(tmp_path, [
        ("9", "t1", "v1", ["EMPTY"] * 20),
        ("9", "t2", "v2", [None] * 2),
    ]))
    cov = route_coverage(df).loc["9"]
    assert cov["trips"] == 2 and cov["dark_trips"] == 1
    assert cov["trip_coverage"] == pytest.approx(0.5)
    # Report-level coverage flatters it — which is exactly why both are reported.
    assert cov["report_coverage"] > cov["trip_coverage"]


def test_a_route_with_no_equipped_vehicles_reads_as_zero_not_absent(tmp_path):
    df = load_occupancy(_write(tmp_path, [("124", "t1", "v1", [None] * 5)]))
    cov = route_coverage(df)
    assert "124" in cov.index
    assert cov.loc["124", "trip_coverage"] == 0.0
    assert cov.loc["124", "dark_trips"] == 1


# ------------------------------------------------------------- crowding


def test_worst_occupancy_is_the_max_not_the_mean(tmp_path):
    """A bus crush-loaded for part of its run is a crowding event; averaging
    over the run hides it the same way averaging over a day does."""
    df = load_occupancy(_write(tmp_path, [
        ("9", "t1", "v1", ["EMPTY", "EMPTY", "CRUSHED_STANDING_ROOM_ONLY", "EMPTY"]),
    ]))
    row = trip_crowding(df).iloc[0]
    assert row["worst_occupancy"] == "CRUSHED_STANDING_ROOM_ONLY"
    assert bool(row["crowded"])


def test_severity_uses_spec_order_not_alphabetical():
    """Alphabetically, CRUSHED_... sorts before EMPTY. Getting this backwards
    would rank the fullest buses as the emptiest."""
    assert OCCUPANCY_RANK["EMPTY"] < OCCUPANCY_RANK["FEW_SEATS_AVAILABLE"]
    assert (OCCUPANCY_RANK["STANDING_ROOM_ONLY"]
            < OCCUPANCY_RANK["CRUSHED_STANDING_ROOM_ONLY"])


def test_a_dark_trip_is_absent_from_crowding_not_counted_as_uncrowded(tmp_path):
    """THE CENTRAL ONE. The observed case: seven route 9 trips report and none
    is crowded, while the eighth — the one a rider counted twelve standees on —
    reports nothing. If the dark trip fell into the denominator as 'not
    crowded', the crowding rate would be a claim about buses nobody measured."""
    df = load_occupancy(_write(tmp_path, [
        ("9", "reported", "v1", ["MANY_SEATS_AVAILABLE"] * 3),
        ("9", "dark", "v2", [None] * 3),
    ]))
    crowd = trip_crowding(df)
    assert set(crowd["trip_id"]) == {"reported"}
    assert len(crowd) == 1 and crowd["crowded"].mean() == 0.0
    # ...and the route table is what tells you the rate covers 1 of 2 trips.
    assert route_coverage(df).loc["9", "dark_trips"] == 1


def test_no_reporting_trips_returns_empty_frame_with_columns(tmp_path):
    df = load_occupancy(_write(tmp_path, [("124", "t1", "v1", [None] * 3)]))
    crowd = trip_crowding(df)
    assert crowd.empty and "worst_occupancy" in crowd.columns
