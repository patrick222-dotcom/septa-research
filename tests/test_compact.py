"""Validate that compaction is lossless for the analyses that use the archive.

The risk being tested: compaction touches an archive that cannot be
re-collected. A dedup key that is too aggressive silently destroys observations
and nothing downstream would notice.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ingest.compact import compact_day, compact_frame, shrink_dtypes  # noqa: E402

T0 = datetime(2026, 8, 3, 8, 0, tzinfo=timezone.utc)


def _vp(polls: int, report_every: int = 2) -> pd.DataFrame:
    """One bus, polled `polls` times, re-reporting every `report_every` polls."""
    rows = []
    for p in range(polls):
        tick = p // report_every
        rows.append({
            "fetched_at": T0 + timedelta(seconds=20 * p),
            "vehicle_id": "5001", "route_id": "62",
            "vehicle_ts": T0 + timedelta(seconds=30 * tick),
            "lat": 39.95 + tick * 0.001, "lon": -75.16,
            "stop_id": "S1", "current_status": 1, "occupancy_status": 2,
        })
    return pd.DataFrame(rows)


def test_repeat_reports_collapse_to_one_row():
    df = compact_frame(_vp(polls=6, report_every=2), "vehicle_positions")
    assert len(df) == 3          # 6 polls, bus reported 3 distinct times
    assert set(df["poll_count"]) == {2}


def test_collapse_preserves_the_observation_window():
    """Replacing N rows with one must keep when it was first and last seen —
    otherwise 'this bus was stationary for 4 minutes' becomes unrecoverable."""
    df = compact_frame(_vp(polls=6, report_every=3), "vehicle_positions")
    first = df.sort_values("first_seen").iloc[0]
    assert first["first_seen"] == T0
    assert first["last_seen"] == T0 + timedelta(seconds=40)  # polls 0,1,2
    assert first["poll_count"] == 3
    assert "fetched_at" not in df.columns


def test_distinct_reports_are_never_merged():
    """Each distinct vehicle_ts is a real observation and must survive."""
    df = compact_frame(_vp(polls=6, report_every=1), "vehicle_positions")
    assert len(df) == 6
    assert (df["poll_count"] == 1).all()


def test_position_history_is_retained():
    """The whole point of the archive is the movement trace — compaction must
    not flatten distinct positions into one."""
    df = compact_frame(_vp(polls=8, report_every=2), "vehicle_positions")
    assert df["lat"].nunique() == 4


def test_changed_prediction_is_kept_unchanged_is_collapsed():
    rows = []
    for p in range(10):
        rows.append({
            "fetched_at": T0 + timedelta(seconds=20 * p),
            "trip_id": "t1", "stop_id": "S9", "stop_sequence": 3,
            # Prediction revised once, halfway through.
            "predicted_time": T0 + timedelta(minutes=10 + (5 if p >= 5 else 0)),
            "delay_s": 60 if p < 5 else 360, "schedule_relationship": 0,
        })
    df = compact_frame(pd.DataFrame(rows), "trip_updates")
    assert len(df) == 2
    assert sorted(df["poll_count"]) == [5, 5]


def test_multiple_vehicles_dedup_independently():
    a, b = _vp(4, 2), _vp(4, 2)
    b["vehicle_id"] = "5002"
    df = compact_frame(pd.concat([a, b], ignore_index=True), "vehicle_positions")
    assert len(df) == 4
    assert set(df["vehicle_id"]) == {"5001", "5002"}


def test_null_fields_are_not_dropped():
    """groupby drops null keys by default; a bus with no assigned trip is a
    real state and losing those rows would be silent data loss."""
    df = _vp(4, 2)
    df["vehicle_ts"] = None
    out = compact_frame(df, "vehicle_positions")
    assert len(out) == 1 and out.iloc[0]["poll_count"] == 4


def test_unknown_feed_passes_through_untouched():
    df = _vp(4, 2)
    out = compact_frame(df, "some_new_feed")
    assert len(out) == len(df)


def test_empty_frame_is_safe():
    assert compact_frame(pd.DataFrame(), "vehicle_positions").empty


def test_dtype_shrink_preserves_values():
    df = shrink_dtypes(_vp(4, 2))
    assert df["lat"].dtype == "float32"
    assert str(df["route_id"].dtype) == "category"
    assert df["lat"].iloc[0] == pytest.approx(39.95, abs=1e-5)


# ------------------------------------------------------------ end to end


def _write_day(root: Path, feed: str, frames: list[pd.DataFrame]) -> Path:
    d = root / "rt" / feed / "dt=2026-08-03"
    d.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(frames):
        f.to_parquet(d / f"{feed}-{i:05d}.parquet")
    return d


def test_compact_day_shrinks_and_reports(tmp_path):
    frames = [_vp(1).assign(fetched_at=T0 + timedelta(seconds=20 * i),
                            vehicle_ts=T0 + timedelta(seconds=30 * (i // 2)))
              for i in range(20)]
    d = _write_day(tmp_path, "vehicle_positions", frames)
    s = compact_day(d, "vehicle_positions")
    assert s["files"] == 20
    assert s["rows_after"] < s["rows_before"]
    assert s["bytes_after"] < s["bytes_before"]
    assert (d.parent / "vehicle_positions-2026-08-03.parquet").exists()


def test_dry_run_writes_nothing(tmp_path):
    d = _write_day(tmp_path, "vehicle_positions", [_vp(4, 2)])
    s = compact_day(d, "vehicle_positions", dry_run=True)
    assert s["bytes_after"] is None
    assert not list(d.parent.glob("*.parquet"))
    assert list(d.glob("*.parquet"))  # sources untouched


def test_delete_source_only_after_verification(tmp_path):
    d = _write_day(tmp_path, "vehicle_positions", [_vp(6, 2)])
    compact_day(d, "vehicle_positions", delete_source=True)
    assert not d.exists()
    out = d.parent / "vehicle_positions-2026-08-03.parquet"
    assert out.exists() and len(pd.read_parquet(out)) == 3


def test_sources_are_kept_by_default(tmp_path):
    """Default must be non-destructive — this operates on an archive that
    cannot be re-collected."""
    d = _write_day(tmp_path, "vehicle_positions", [_vp(6, 2)])
    compact_day(d, "vehicle_positions")
    assert d.exists() and list(d.glob("*.parquet"))
