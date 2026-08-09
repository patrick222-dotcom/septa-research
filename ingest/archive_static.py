"""Snapshot the GTFS static feed, so the schedule baseline does not depend on
anyone else's archive.

WHY THIS EXISTS
---------------
`gtfs_public.zip` serves only the *current* feed. There is no "give me the
version that was live in July" parameter, and the `septadev/GTFS` repo is a
changelog — it has never contained GTFS files. So the schedule is perishable in
the same way the real-time feed is, just on a slower clock.

Transitland archives SEPTA feed versions and is the right place to backfill
history you did not capture. But a third-party archive having no gap at exactly
the New Bus Network cutover is an assumption, not a guarantee, and the cost of
being wrong is the entire before/after comparison. A few MB per version removes
the assumption.

Content-addressed: the feed is hashed and a byte-identical feed is not stored
twice, so running this hourly is cheap and safe. SEPTA publishes new versions
every week or two, so most runs are a no-op.

Usage
-----
    python -m ingest.archive_static                 # snapshot if changed
    python -m ingest.archive_static --force         # store even if unchanged
    python -m ingest.archive_static --list          # what has been captured
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import GTFS_STATIC_ZIP, RAW_DIR, USER_AGENT  # noqa: E402

log = logging.getLogger("archive_static")

TIMEOUT_S = 120
# GTFS feeds are single-digit MB. Anything far larger is a redirect to an error
# page or a captive portal, not a feed.
MAX_BYTES = 200 * 1024 * 1024


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def fetch(url: str = GTFS_STATIC_ZIP) -> bytes:
    r = requests.get(url, timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    if len(r.content) > MAX_BYTES:
        raise ValueError(f"refusing {len(r.content)} bytes from {url} — not a GTFS feed")
    return r.content


def feed_identity(payload: bytes) -> dict:
    """Hash plus whatever the feed says about itself.

    `feed_info.txt` carries feed_start_date/feed_end_date/feed_version, which is
    how you later match a snapshot to the changelog entry that describes it.
    """
    ident = {"sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}

    def _read_feed_info(zf: zipfile.ZipFile, into: dict) -> bool:
        if "feed_info.txt" not in zf.namelist():
            return False
        with zf.open("feed_info.txt") as fh:
            lines = fh.read().decode("utf-8-sig").splitlines()
        if len(lines) < 2:
            return False
        hdr = [h.strip() for h in lines[0].split(",")]
        row = [v.strip() for v in lines[1].split(",")]
        info = dict(zip(hdr, row))
        for k in ("feed_version", "feed_start_date", "feed_end_date"):
            if k in info:
                into[k] = info[k]
        return True

    try:
        import io

        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            names = zf.namelist()
            ident["files"] = len(names)
            if not _read_feed_info(zf, ident):
                # SEPTA's gtfs_public.zip holds google_bus.zip and
                # google_rail.zip rather than any .txt, so feed_info lives one
                # level down. Without this the version reads as "?" and a
                # snapshot cannot be matched to its changelog entry.
                for inner in (n for n in names if n.endswith(".zip")):
                    with zf.open(inner) as fh:
                        blob = io.BytesIO(fh.read())
                    with zipfile.ZipFile(blob) as izf:
                        if _read_feed_info(izf, ident):
                            ident["feed_source"] = inner
                            break
    except zipfile.BadZipFile:
        # Worth recording rather than raising: a non-zip response is usually an
        # outage page, and knowing the feed was broken at time T is a finding.
        ident["error"] = "not a valid zip"
    return ident


def load_index(root: Path) -> list[dict]:
    f = root / "gtfs_static" / "index.json"
    if not f.exists():
        return []
    try:
        return json.loads(f.read_text())
    except json.JSONDecodeError:
        log.warning("index.json is corrupt; starting a new one (existing zips are kept)")
        return []


def snapshot(root: Path = RAW_DIR, url: str = GTFS_STATIC_ZIP, force: bool = False) -> dict:
    payload = fetch(url)
    ident = feed_identity(payload)
    index = load_index(root)

    if not force and any(e.get("sha256") == ident["sha256"] for e in index):
        log.info("feed unchanged (sha %s) — nothing stored", ident["sha256"][:12])
        return {**ident, "stored": False}

    now = _utc_now()
    out_dir = root / "gtfs_static"
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"gtfs-{now.strftime('%Y%m%dT%H%M%SZ')}-{ident['sha256'][:12]}.zip"
    (out_dir / name).write_bytes(payload)

    entry = {**ident, "captured_at": now.isoformat(), "file": name, "url": url}
    # Storage is content-addressed, so one entry per unique feed. Appending
    # blindly would let --force (or a re-run after index corruption) grow the
    # index past what is actually on disk, and the index is the thing you later
    # trust to say how often the feed really changed.
    index = [e for e in index if e.get("sha256") != ident["sha256"]]
    index.append(entry)
    index.sort(key=lambda e: e["captured_at"])
    (out_dir / "index.json").write_text(json.dumps(index, indent=2) + "\n")

    log.info("stored %s (%.1f MB, feed_version=%s)",
             name, len(payload) / 1e6, ident.get("feed_version", "?"))
    return {**entry, "stored": True}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url", default=GTFS_STATIC_ZIP)
    p.add_argument("--out", type=Path, default=RAW_DIR)
    p.add_argument("--force", action="store_true", help="store even if byte-identical")
    p.add_argument("--list", action="store_true", help="show what has been captured")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    if args.list:
        index = load_index(args.out)
        if not index:
            print("no snapshots yet")
            return 0
        print(f"{len(index)} snapshot(s):")
        for e in index:
            print(f"  {e['captured_at'][:19]}  {e.get('feed_version','?'):>12}  "
                  f"{e['bytes']/1e6:6.1f} MB  {e['sha256'][:12]}")
        return 0

    try:
        res = snapshot(args.out, args.url, force=args.force)
    except Exception as exc:  # noqa: BLE001 — runs unattended alongside the RT archiver
        log.error("snapshot failed: %s: %s", type(exc).__name__, exc)
        return 1

    print("stored" if res["stored"] else "unchanged", res["sha256"][:12])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
