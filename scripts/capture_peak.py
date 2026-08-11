"""Focused peak capture: one row per vehicle report, with occupancy.

A narrow companion to `ingest/archive_rt.py`, for when you want a specific
window on a specific corridor and do not want to stand up the full archiver.
It writes a single flat CSV that is small enough to commit, keyed on
`(vehicle_id, vehicle_ts)` so repeat polls of an unchanged report collapse the
same way compaction does.

Usage
-----
    python -m scripts.capture_peak --until 09:30 --out data/derived/peak.csv
    python -m scripts.capture_peak --minutes 45 --routes 9,32,35,61,65
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import logging
import sys
import time
from pathlib import Path

import requests
from google.transit import gtfs_realtime_pb2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import RT_ENDPOINTS, USER_AGENT  # noqa: E402

log = logging.getLogger("capture_peak")

OCCUPANCY = {v: k for k, v in gtfs_realtime_pb2.VehiclePosition.OccupancyStatus.items()}
FIELDS = [
    "vehicle_ts", "fetched_at", "route_id", "direction_id", "trip_id",
    "vehicle_id", "occupancy_status", "occupancy_pct", "lat", "lon",
    "stop_sequence", "stop_id", "current_status",
]


def poll(session: requests.Session, routes: set[str] | None) -> list[dict]:
    """One fetch of vehicle_positions, flattened to rows."""
    resp = session.get(RT_ENDPOINTS["vehicle_positions"], timeout=30)
    resp.raise_for_status()
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(resp.content)
    fetched_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    rows = []
    for entity in feed.entity:
        if not entity.HasField("vehicle"):
            continue
        v = entity.vehicle
        route = (v.trip.route_id or "").strip()
        if routes is not None and route not in routes:
            continue
        rows.append({
            "vehicle_ts": v.timestamp or "",
            "fetched_at": fetched_at,
            "route_id": route,
            "direction_id": v.trip.direction_id if v.trip.HasField("direction_id") else "",
            "trip_id": v.trip.trip_id,
            "vehicle_id": v.vehicle.id,
            # Absence is data: an unpopulated field is not an empty bus, and the
            # two must stay distinguishable downstream.
            "occupancy_status": OCCUPANCY.get(v.occupancy_status, "") if v.HasField("occupancy_status") else "",
            "occupancy_pct": v.occupancy_percentage if v.HasField("occupancy_percentage") else "",
            "lat": round(v.position.latitude, 6) if v.HasField("position") else "",
            "lon": round(v.position.longitude, 6) if v.HasField("position") else "",
            "stop_sequence": v.current_stop_sequence if v.HasField("current_stop_sequence") else "",
            "stop_id": v.stop_id,
            "current_status": v.current_status,
        })
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--routes", default="", help="comma-separated route ids; empty = all routes")
    ap.add_argument("--interval", type=float, default=20.0)
    ap.add_argument("--minutes", type=float, help="stop after N minutes")
    ap.add_argument("--until", help="stop at HH:MM local time")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    routes = {r.strip() for r in args.routes.split(",") if r.strip()} or None
    now = dt.datetime.now()
    if args.until:
        h, m = (int(x) for x in args.until.split(":"))
        deadline = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if deadline <= now:
            deadline += dt.timedelta(days=1)
    elif args.minutes:
        deadline = now + dt.timedelta(minutes=args.minutes)
    else:
        ap.error("give --until or --minutes")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    # Dedup on the bus's own report, not on our poll, so a 20s cadence over a
    # 30s reporting interval does not inflate the file.
    seen: set[tuple] = set()
    written = polls = errors = 0
    with args.out.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        while dt.datetime.now() < deadline:
            started = time.monotonic()
            try:
                for row in poll(session, routes):
                    key = (row["vehicle_id"], row["vehicle_ts"])
                    if key in seen:
                        continue
                    seen.add(key)
                    writer.writerow(row)
                    written += 1
                fh.flush()
                polls += 1
            except Exception as exc:  # a transient feed error must not end the window
                errors += 1
                log.warning("poll failed (%d so far): %s", errors, exc)
            if polls % 15 == 0:
                log.info("%d polls, %d rows", polls, written)
            time.sleep(max(0.0, args.interval - (time.monotonic() - started)))

    log.info("done: %d polls, %d rows, %d errors -> %s", polls, written, errors, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
