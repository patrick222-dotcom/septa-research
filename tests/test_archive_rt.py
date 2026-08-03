"""Round-trip the GTFS-RT parsers against synthetic protobuf payloads.

These parsers cannot be tested against the live feed from a sandbox, and a
silent parsing bug would corrupt an archive that is impossible to re-collect.
So we build real FeedMessage protobufs, serialize them, and assert the parsers
recover the values.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from google.transit import gtfs_realtime_pb2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ingest.archive_rt import (  # noqa: E402
    parse_service_alerts,
    parse_transitview,
    parse_trip_updates,
    parse_vehicle_positions,
    poll_feed,
)

FETCHED = datetime(2026, 8, 3, 12, 0, 0, tzinfo=timezone.utc)
VEH_TS = int(datetime(2026, 8, 3, 11, 59, 45, tzinfo=timezone.utc).timestamp())


def _vehicle_feed() -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"

    e = feed.entity.add()
    e.id = "v1"
    v = e.vehicle
    v.trip.trip_id = "trip-100"
    v.trip.route_id = "47M"
    v.trip.direction_id = 1
    v.trip.start_date = "20260803"
    v.vehicle.id = "8421"
    v.vehicle.label = "8421"
    v.position.latitude = 39.9526
    v.position.longitude = -75.1652
    v.position.bearing = 180.0
    v.timestamp = VEH_TS
    v.stop_id = "S-900"
    v.current_status = gtfs_realtime_pb2.VehiclePosition.IN_TRANSIT_TO

    # An entity with no vehicle must be skipped, not crash the parse.
    feed.entity.add().id = "not-a-vehicle"
    return feed.SerializeToString()


def _trip_update_feed() -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    e = feed.entity.add()
    e.id = "tu1"
    tu = e.trip_update
    tu.trip.trip_id = "trip-100"
    tu.trip.route_id = "47M"
    tu.vehicle.id = "8421"
    for seq, delay in ((1, 0), (2, 120), (3, 305)):
        stu = tu.stop_time_update.add()
        stu.stop_id = f"S-{900 + seq}"
        stu.stop_sequence = seq
        stu.arrival.delay = delay
        stu.arrival.time = VEH_TS + seq * 60
    return feed.SerializeToString()


def test_vehicle_positions_round_trip():
    df = parse_vehicle_positions(_vehicle_feed(), FETCHED)
    assert len(df) == 1, "the non-vehicle entity should be skipped"
    row = df.iloc[0]
    assert row["route_id"] == "47M"
    assert row["trip_id"] == "trip-100"
    assert row["vehicle_id"] == "8421"
    assert row["direction_id"] == 1
    # GTFS-RT stores position as protobuf `float` (32-bit), so archived
    # coordinates carry ~1e-5 degrees (~1 m) of precision, not full float64.
    # Fine for segment speeds; don't build sub-meter claims on it.
    assert row["lat"] == pytest.approx(39.9526, abs=1e-5)
    assert row["lon"] == pytest.approx(-75.1652, abs=1e-5)
    assert row["stop_id"] == "S-900"


def test_vehicle_timestamp_is_distinct_from_fetch_time():
    """Dedup depends on vehicle_ts, so it must not be silently set to fetched_at."""
    df = parse_vehicle_positions(_vehicle_feed(), FETCHED)
    row = df.iloc[0]
    assert row["fetched_at"] == FETCHED
    assert row["vehicle_ts"] != FETCHED
    assert (FETCHED - row["vehicle_ts"]).total_seconds() == pytest.approx(15)


def test_trip_updates_flatten_to_one_row_per_stop():
    df = parse_trip_updates(_trip_update_feed(), FETCHED)
    assert len(df) == 3
    assert list(df["stop_sequence"]) == [1, 2, 3]
    assert list(df["delay_s"]) == [0, 120, 305]
    assert set(df["route_id"]) == {"47M"}


def test_empty_feeds_produce_empty_frames():
    empty = gtfs_realtime_pb2.FeedMessage()
    empty.header.gtfs_realtime_version = "2.0"
    payload = empty.SerializeToString()
    assert parse_vehicle_positions(payload, FETCHED).empty
    assert parse_trip_updates(payload, FETCHED).empty


def test_transitview_json_parses():
    doc = {
        "routes": [
            {
                "17": [
                    {"lat": "39.94", "lng": "-75.16", "VehicleID": "5512",
                     "BlockID": "1701", "Direction": "NorthBound",
                     "destination": "Front-Market", "late": "4",
                     "Offset_sec": "240", "trip": "t-1"},
                    # Malformed coordinates must yield None, not raise.
                    {"lat": None, "lng": "bogus", "VehicleID": "5513", "late": "0"},
                ]
            }
        ]
    }
    df = parse_transitview(json.dumps(doc).encode(), FETCHED)
    assert len(df) == 2
    assert set(df["route_id"]) == {"17"}
    assert df.iloc[0]["late_min"] == 4.0
    assert df.iloc[0]["lat"] == pytest.approx(39.94)
    assert pd.isna(df.iloc[1]["lat"]) and pd.isna(df.iloc[1]["lon"])


def test_poll_writes_partitioned_parquet(tmp_path, monkeypatch):
    """A successful poll must land in dt=<date>/ so a month reads as one dataset."""
    class FakeResp:
        content = _vehicle_feed()
        def raise_for_status(self): pass

    class FakeSession:
        def get(self, url, timeout=None): return FakeResp()

    res = poll_feed(FakeSession(), "vehicle_positions", "http://x", tmp_path)
    assert res.error is None and res.rows == 1
    assert res.path.exists()
    assert res.path.parent.name.startswith("dt=")
    assert res.path.parent.parent.name == "vehicle_positions"
    assert len(pd.read_parquet(res.path)) == 1


def test_poll_reports_errors_without_raising(tmp_path):
    """A failing feed must return an error, never propagate -- the loop has to
    survive SEPTA outages unattended."""
    class BoomSession:
        def get(self, url, timeout=None): raise ConnectionError("network down")

    res = poll_feed(BoomSession(), "vehicle_positions", "http://x", tmp_path)
    assert res.error is not None and "ConnectionError" in res.error
    assert res.rows == 0 and res.path is None


def test_empty_poll_writes_no_file(tmp_path):
    """Overnight there are no buses; don't litter the archive with empty files."""
    empty = gtfs_realtime_pb2.FeedMessage()
    empty.header.gtfs_realtime_version = "2.0"

    class EmptyResp:
        content = empty.SerializeToString()
        def raise_for_status(self): pass

    class S:
        def get(self, url, timeout=None): return EmptyResp()

    res = poll_feed(S(), "vehicle_positions", "http://x", tmp_path)
    assert res.error is None and res.rows == 0 and res.path is None
    assert not list(tmp_path.rglob("*.parquet"))


# --------------------------------------------------------- service alerts


def _alert_feed() -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"

    e = feed.entity.add()
    e.id = "alert-1"
    a = e.alert
    a.cause = gtfs_realtime_pb2.Alert.CONSTRUCTION
    a.effect = gtfs_realtime_pb2.Alert.DETOUR
    a.header_text.translation.add(text="Route 9 detour", language="en")
    a.description_text.translation.add(text="Ridge Ave closed", language="en")
    per = a.active_period.add()
    per.start = VEH_TS
    per.end = VEH_TS + 86400
    # Two informed entities: the alert affects a route and a specific stop.
    a.informed_entity.add().route_id = "9"
    a.informed_entity.add().stop_id = "S-42"

    # A non-alert entity must be skipped.
    feed.entity.add().id = "not-an-alert"
    return feed.SerializeToString()


def test_alerts_fan_out_one_row_per_informed_entity():
    """Flattening here is what lets the confound log join to route_id later
    without unpacking nested protobuf at analysis time."""
    df = parse_service_alerts(_alert_feed(), FETCHED)
    assert len(df) == 2
    assert set(df["route_id"].dropna()) == {"9"}
    assert set(df["stop_id"].dropna()) == {"S-42"}
    assert (df["alert_id"] == "alert-1").all()


def test_alert_carries_cause_effect_and_window():
    df = parse_service_alerts(_alert_feed(), FETCHED)
    row = df.iloc[0]
    assert row["effect"] == gtfs_realtime_pb2.Alert.DETOUR
    assert row["cause"] == gtfs_realtime_pb2.Alert.CONSTRUCTION
    assert row["header"] == "Route 9 detour"
    assert (row["active_end"] - row["active_start"]).total_seconds() == 86400


def test_alert_without_active_period_still_recorded():
    """No active_period means 'active now until withdrawn' — dropping those
    would silently lose open-ended detours, the ones most likely to confound."""
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    a = feed.entity.add()
    a.id = "open-ended"
    a.alert.informed_entity.add().route_id = "27"
    a.alert.header_text.translation.add(text="Stop closed", language="en")

    df = parse_service_alerts(feed.SerializeToString(), FETCHED)
    assert len(df) == 1
    assert df.iloc[0]["route_id"] == "27"
    assert pd.isna(df.iloc[0]["active_start"])


def test_empty_alert_feed_is_empty_frame():
    empty = gtfs_realtime_pb2.FeedMessage()
    empty.header.gtfs_realtime_version = "2.0"
    assert parse_service_alerts(empty.SerializeToString(), FETCHED).empty
