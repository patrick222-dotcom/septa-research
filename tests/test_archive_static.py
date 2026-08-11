"""Validate GTFS static snapshotting against synthetic feeds.

The failure that matters: storing a duplicate every run (disk bloat, and an
index that lies about how often the feed actually changed), or *not* storing a
genuinely changed feed.
"""

from __future__ import annotations

import io
import json
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ingest.archive_static import feed_identity, load_index, snapshot  # noqa: E402

START = datetime(2026, 7, 26, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """A UTC clock that advances 30s per reading, replacing the real one.

    Snapshot filenames embed a whole-second timestamp, so under the real clock
    whether two snapshots in quick succession shared a filename came down to
    which side of a second boundary they landed on — and that coin flip, not
    the archiver's logic, decided whether these tests passed. Advancing every
    reading pins the harder case: no two snapshots can ever collide by
    accident, so anything that keeps the archive consistent has to do it on
    purpose.
    """
    now = {"t": START}

    def _now():
        now["t"] += timedelta(seconds=30)
        return now["t"]

    monkeypatch.setattr("ingest.archive_static._utc_now", _now)
    return now


def _entry(name: str) -> zipfile.ZipInfo:
    """A zip member with a pinned timestamp.

    Passing a bare name to writestr stamps the member with the current time,
    which zip stores at two-second resolution — so two feeds built from
    identical inputs either side of a boundary differ byte-for-byte. Every
    assertion here about two feeds hashing the same, or a re-fetch of an
    unchanged feed being recognised as unchanged, would then turn on when the
    test happened to run.
    """
    return zipfile.ZipInfo(name, date_time=(2026, 7, 26, 12, 0, 0))


def _zip(feed_version: str = "v1", extra: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            _entry("feed_info.txt"),
            "feed_publisher_name,feed_version,feed_start_date,feed_end_date\n"
            f"SEPTA,{feed_version},20260712,20260808\n",
        )
        zf.writestr(_entry("stops.txt"), "stop_id,stop_name\nS1,Alpha\n" + extra)
    return buf.getvalue()


@pytest.fixture
def fetch(monkeypatch):
    """Control what the 'network' returns."""
    box = {"payload": _zip()}
    monkeypatch.setattr("ingest.archive_static.fetch", lambda url: box["payload"])
    return box


def test_identity_extracts_feed_metadata():
    ident = feed_identity(_zip("v202607261"))
    assert ident["feed_version"] == "v202607261"
    assert ident["feed_start_date"] == "20260712"
    assert ident["files"] == 2
    assert len(ident["sha256"]) == 64


def test_identical_feeds_hash_identically():
    assert feed_identity(_zip())["sha256"] == feed_identity(_zip())["sha256"]


def test_changed_feed_hashes_differently():
    assert feed_identity(_zip("v1"))["sha256"] != feed_identity(_zip("v2"))["sha256"]


def test_first_snapshot_is_stored(tmp_path, fetch):
    res = snapshot(tmp_path)
    assert res["stored"]
    zips = list((tmp_path / "gtfs_static").glob("*.zip"))
    assert len(zips) == 1
    assert res["sha256"][:12] in zips[0].name


def test_unchanged_feed_is_not_stored_twice(tmp_path, fetch):
    """Running hourly must not accumulate identical copies."""
    assert snapshot(tmp_path)["stored"]
    for _ in range(3):
        assert not snapshot(tmp_path)["stored"]
    assert len(list((tmp_path / "gtfs_static").glob("*.zip"))) == 1
    assert len(load_index(tmp_path)) == 1


def test_changed_feed_is_stored(tmp_path, fetch):
    snapshot(tmp_path)
    fetch["payload"] = _zip("v2", extra="S2,Bravo\n")
    assert snapshot(tmp_path)["stored"]
    assert len(list((tmp_path / "gtfs_static").glob("*.zip"))) == 2

    index = load_index(tmp_path)
    assert len(index) == 2
    assert [e["feed_version"] for e in index] == ["v1", "v2"]


def test_force_rewrites_without_inflating_the_index(tmp_path, fetch):
    """Storage is content-addressed, so --force re-writes the same file rather
    than making a second copy — and must not leave a phantom index entry
    claiming a change that never happened."""
    first = snapshot(tmp_path)
    again = snapshot(tmp_path, force=True)
    assert again["stored"]
    assert again["file"] == first["file"]
    assert again["rewrote"] and not first["rewrote"]
    assert len(list((tmp_path / "gtfs_static").glob("*.zip"))) == 1

    index = load_index(tmp_path)
    assert len(index) == 1
    # A rewrite is a fact about the run, not about the feed version, so it must
    # not end up in the record of what was captured.
    assert "rewrote" not in index[0]


def test_forced_rewrite_keeps_the_original_capture_time(tmp_path, fetch):
    """The index answers 'when did this version of the feed first appear'. A
    repair run days later must not restamp it as having appeared then."""
    first = snapshot(tmp_path)
    again = snapshot(tmp_path, force=True)
    assert again["captured_at"] == first["captured_at"]
    assert load_index(tmp_path)[0]["captured_at"] == first["captured_at"]


def test_rewrite_after_losing_the_index_does_not_duplicate_the_file(tmp_path, fetch):
    """The zips are the archive and the index only describes them, so a re-store
    has to find the existing copy on disk without the index's help."""
    first = snapshot(tmp_path)
    (tmp_path / "gtfs_static" / "index.json").unlink()
    again = snapshot(tmp_path, force=True)
    assert again["file"] == first["file"]
    # Recovered from the filename, which is whole-second; the test clock has no
    # sub-second component, so this is exact here.
    assert again["captured_at"] == first["captured_at"]
    assert len(list((tmp_path / "gtfs_static").glob("*.zip"))) == 1
    assert len(load_index(tmp_path)) == 1


def test_index_never_outgrows_files_on_disk(tmp_path, fetch):
    """The index is what you later trust to say how often the feed changed, so
    it must not drift from reality across a mix of forced and normal runs."""
    for version in ("v1", "v2", "v2", "v3"):
        fetch["payload"] = _zip(version)
        snapshot(tmp_path, force=(version == "v2"))
    index = load_index(tmp_path)
    files = list((tmp_path / "gtfs_static").glob("*.zip"))
    assert len(index) == len(files) == 3
    assert [e["feed_version"] for e in index] == ["v1", "v2", "v3"]
    # Matching counts could still be two different sets of three; every file on
    # disk has to be the file some index entry names.
    assert {e["file"] for e in index} == {p.name for p in files}


def test_corrupt_index_does_not_destroy_stored_zips(tmp_path, fetch):
    """An unreadable index must not take the archive down with it."""
    first = snapshot(tmp_path)
    (tmp_path / "gtfs_static" / "index.json").write_text("{not json")
    assert load_index(tmp_path) == []
    again = snapshot(tmp_path)
    assert again["stored"]                 # re-stores rather than silently skipping
    assert again["file"] == first["file"]  # into the file it was already in
    assert len(list((tmp_path / "gtfs_static").glob("*.zip"))) == 1


def test_non_zip_response_is_recorded_not_raised(tmp_path, monkeypatch):
    """An outage page instead of a feed is a finding, not a crash — the archiver
    runs unattended next to the RT poller."""
    monkeypatch.setattr("ingest.archive_static.fetch", lambda url: b"<html>503</html>")
    res = snapshot(tmp_path)
    assert res["stored"] and res["error"] == "not a valid zip"
    assert json.loads((tmp_path / "gtfs_static" / "index.json").read_text())[0]["error"]


# ------------------------------------------------- nested (SEPTA's layout)


def _nested_zip(feed_version: str = "v202607261") -> bytes:
    """SEPTA's real shape: gtfs_public.zip contains google_bus.zip and
    google_rail.zip, with no .txt at the top level at all."""
    def inner(fv: str) -> bytes:
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr(_entry("feed_info.txt"),
                       "feed_publisher_name,feed_version,feed_start_date,feed_end_date\n"
                       f"SEPTA,{fv},20260712,20260808\n")
            z.writestr(_entry("stops.txt"), "stop_id,stop_name\nS1,Alpha\n")
        return b.getvalue()

    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr(_entry("google_bus.zip"), inner(feed_version))
        z.writestr(_entry("google_rail.zip"), inner(feed_version))
    return outer.getvalue()


def test_identity_descends_into_nested_feed_zips():
    """Without this the version reads as '?' and a snapshot cannot be matched
    to the changelog entry describing it."""
    ident = feed_identity(_nested_zip("v202607261"))
    assert ident["feed_version"] == "v202607261"
    assert ident["feed_start_date"] == "20260712"
    assert ident["feed_source"] == "google_bus.zip"


def test_nested_and_flat_are_still_distinguished_by_hash():
    assert feed_identity(_nested_zip("v1"))["sha256"] != feed_identity(_zip("v1"))["sha256"]


def test_nested_zip_without_feed_info_does_not_crash():
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as z:
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as iz:
            iz.writestr(_entry("stops.txt"), "stop_id\nS1\n")
        z.writestr(_entry("google_bus.zip"), inner.getvalue())
    ident = feed_identity(outer.getvalue())
    assert "feed_version" not in ident
    assert ident["files"] == 1        # still records what it saw
    assert "error" not in ident       # a valid zip, just without feed_info
