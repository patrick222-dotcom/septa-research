"""Archive SEPTA real-time bus data to parquet.

WHY THIS IS THE FIRST THING TO RUN
----------------------------------
GTFS-RT is a *live* feed. SEPTA does not publish history. Every minute this is
not running is a minute of the before/after natural experiment that is gone
permanently.

The New Bus Network changes routes 35, 47M, 62, 78, 80, 89 and 106 in
August 2026. Observations of those routes under the *old* network are a
non-reproducible asset. Start this now, worry about analysis later.

Usage
-----
    python -m ingest.archive_rt --once          # smoke test, one poll
    python -m ingest.archive_rt                 # run forever, 20s interval
    python -m ingest.archive_rt --interval 30 --source transitview

Output
------
data/raw/rt/<feed>/dt=YYYY-MM-DD/<feed>-YYYYMMDDTHHMMSSZ.parquet

One file per poll, Hive-partitioned by date so a whole month reads with
pandas.read_parquet("data/raw/rt/vehicle_positions").
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import signal
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import RAW_DIR, RT_ENDPOINTS, USER_AGENT  # noqa: E402

log = logging.getLogger("archive_rt")

# Polling faster than ~15s just re-reads an unchanged feed and wastes disk;
# slower than ~60s and you start aliasing over dwell events at stops.
DEFAULT_INTERVAL_S = 20
REQUEST_TIMEOUT_S = 20


class Stop(Exception):
    """Raised on SIGINT/SIGTERM so the loop exits cleanly mid-sleep."""


@dataclass
class PollResult:
    feed: str
    rows: int
    path: Path | None
    error: str | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    return s


# ---------------------------------------------------------------- parsers


def parse_vehicle_positions(payload: bytes, fetched_at: datetime) -> pd.DataFrame:
    """Parse a GTFS-RT VehiclePosition protobuf into a flat frame."""
    from google.transit import gtfs_realtime_pb2

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(payload)

    rows = []
    for entity in feed.entity:
        if not entity.HasField("vehicle"):
            continue
        v = entity.vehicle
        rows.append(
            {
                "fetched_at": fetched_at,
                "entity_id": entity.id,
                "trip_id": v.trip.trip_id or None,
                "route_id": v.trip.route_id or None,
                "direction_id": v.trip.direction_id if v.trip.HasField("direction_id") else None,
                "start_date": v.trip.start_date or None,
                "vehicle_id": v.vehicle.id or None,
                "vehicle_label": v.vehicle.label or None,
                "lat": v.position.latitude if v.HasField("position") else None,
                "lon": v.position.longitude if v.HasField("position") else None,
                "bearing": v.position.bearing if v.HasField("position") else None,
                "speed": v.position.speed if v.HasField("position") else None,
                # vehicle.timestamp is when the *bus* reported, not when we polled.
                # Dedup on this, never on fetched_at.
                "vehicle_ts": (
                    datetime.fromtimestamp(v.timestamp, timezone.utc) if v.timestamp else None
                ),
                "stop_id": v.stop_id or None,
                "current_status": v.current_status if v.HasField("current_status") else None,
                "occupancy_status": (
                    v.occupancy_status if v.HasField("occupancy_status") else None
                ),
            }
        )
    return pd.DataFrame(rows)


def parse_trip_updates(payload: bytes, fetched_at: datetime) -> pd.DataFrame:
    """Parse GTFS-RT TripUpdate protobuf, one row per stop_time_update.

    This is the direct measure of schedule adherence: `delay` at each stop.
    """
    from google.transit import gtfs_realtime_pb2

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(payload)

    rows = []
    for entity in feed.entity:
        if not entity.HasField("trip_update"):
            continue
        tu = entity.trip_update
        for stu in tu.stop_time_update:
            ev = stu.arrival if stu.HasField("arrival") else stu.departure
            rows.append(
                {
                    "fetched_at": fetched_at,
                    "trip_id": tu.trip.trip_id or None,
                    "route_id": tu.trip.route_id or None,
                    "direction_id": (
                        tu.trip.direction_id if tu.trip.HasField("direction_id") else None
                    ),
                    "start_date": tu.trip.start_date or None,
                    "vehicle_id": tu.vehicle.id or None,
                    "stop_id": stu.stop_id or None,
                    "stop_sequence": stu.stop_sequence if stu.HasField("stop_sequence") else None,
                    "delay_s": ev.delay if ev is not None and ev.HasField("delay") else None,
                    "predicted_time": (
                        datetime.fromtimestamp(ev.time, timezone.utc)
                        if ev is not None and ev.time
                        else None
                    ),
                    "schedule_relationship": (
                        stu.schedule_relationship
                        if stu.HasField("schedule_relationship")
                        else None
                    ),
                }
            )
    return pd.DataFrame(rows)


def parse_service_alerts(payload: bytes, fetched_at: datetime) -> pd.DataFrame:
    """Parse GTFS-RT ServiceAlerts, one row per (alert, informed entity).

    These are the confound log for the before/after design. A detour, a street
    closure, or a shuttle replacement on a comparison route during the study
    window produces a speed and reliability change that has nothing to do with
    the New Bus Network — and the vehicle feed cannot tell you which it was.
    Without alerts you are left explaining anomalies after the fact instead of
    excluding them.

    Fanned out to one row per informed entity so it joins directly to route_id
    or stop_id without unpacking nested structures later.
    """
    from google.transit import gtfs_realtime_pb2

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(payload)

    def _txt(translated) -> str | None:
        return translated.translation[0].text if translated.translation else None

    rows = []
    for entity in feed.entity:
        if not entity.HasField("alert"):
            continue
        a = entity.alert
        # An alert with no active_period is active now and until withdrawn.
        periods = list(a.active_period) or [None]
        entities = list(a.informed_entity) or [None]
        for period in periods:
            for informed in entities:
                rows.append({
                    "fetched_at": fetched_at,
                    "alert_id": entity.id,
                    "cause": a.cause if a.HasField("cause") else None,
                    "effect": a.effect if a.HasField("effect") else None,
                    "header": _txt(a.header_text),
                    "description": _txt(a.description_text),
                    "active_start": (
                        datetime.fromtimestamp(period.start, timezone.utc)
                        if period is not None and period.start else None
                    ),
                    "active_end": (
                        datetime.fromtimestamp(period.end, timezone.utc)
                        if period is not None and period.end else None
                    ),
                    "route_id": (informed.route_id or None) if informed is not None else None,
                    "stop_id": (informed.stop_id or None) if informed is not None else None,
                    "trip_id": (
                        (informed.trip.trip_id or None)
                        if informed is not None and informed.HasField("trip") else None
                    ),
                })
    return pd.DataFrame(rows)


def parse_transitview(payload: bytes, fetched_at: datetime) -> pd.DataFrame:
    """Parse SEPTA's TransitViewAll JSON.

    Fallback for when the protobuf endpoints move or you'd rather not depend on
    protobuf. Lower fidelity than GTFS-RT (no occupancy, coarser trip linkage)
    but it carries `late`, which is schedule deviation in minutes.
    """
    import json

    doc = json.loads(payload)
    # Shape is {"routes": [ { "<route>": [ {bus}, ... ] } ]} -- awkward but stable.
    buses = []
    for group in doc.get("routes", []):
        for route_id, vehicles in group.items():
            for b in vehicles or []:
                buses.append((route_id, b))

    rows = []
    for route_id, b in buses:
        rows.append(
            {
                "fetched_at": fetched_at,
                "route_id": route_id,
                "vehicle_id": b.get("VehicleID"),
                "trip_id": b.get("trip"),
                "block_id": b.get("BlockID"),
                "lat": _as_float(b.get("lat")),
                "lon": _as_float(b.get("lng")),
                "direction": b.get("Direction"),
                "destination": b.get("destination"),
                "late_min": _as_float(b.get("late")),
                "offset_s": _as_float(b.get("Offset_sec")),
            }
        )
    return pd.DataFrame(rows)


def _as_float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


PARSERS = {
    "vehicle_positions": parse_vehicle_positions,
    "trip_updates": parse_trip_updates,
    "transitview": parse_transitview,
    "service_alerts": parse_service_alerts,
}


# ------------------------------------------------------------------ poll


def poll_feed(session: requests.Session, feed: str, url: str, out_root: Path) -> PollResult:
    fetched_at = _utc_now()
    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT_S)
        resp.raise_for_status()
        df = PARSERS[feed](resp.content, fetched_at)
    except Exception as exc:  # noqa: BLE001 - a bad poll must never kill the loop
        return PollResult(feed, 0, None, f"{type(exc).__name__}: {exc}")

    if df.empty:
        # Normal overnight when no buses are running. Don't write empty files.
        return PollResult(feed, 0, None)

    day = fetched_at.strftime("%Y-%m-%d")
    stamp = fetched_at.strftime("%Y%m%dT%H%M%SZ")
    out_dir = out_root / "rt" / feed / f"dt={day}"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{feed}-{stamp}.parquet"
    df.to_parquet(path, index=False, compression="zstd")
    return PollResult(feed, len(df), path)


class KeepAwake:
    """Hold a Windows power request for as long as the archiver is polling.

    `powercfg /change standby-timeout-ac 0` is not sufficient on a Modern
    Standby (S0 low power idle) machine, which is most laptops made since about
    2019. There, the system does not idle-sleep on a timer -- it enters Modern
    Standby when the display goes off, which is a *separate* timeout, 30 minutes
    by default. Once in Modern Standby the Desktop Activity Moderator suspends
    ordinary Win32 processes, so the archiver stops polling while its PID stays
    alive and its log shows no error. Observed on the capture host: 20.8 minutes
    lost from the middle of an AM peak, with the process apparently healthy
    either side.

    SetThreadExecutionState is the documented fix and needs no elevation and no
    change to the machine's power policy, so it travels with the code to any
    host. ES_DISPLAY_REQUIRED is included deliberately: on Modern Standby the
    display timeout is the trigger, and ES_SYSTEM_REQUIRED alone does not
    reliably prevent the transition. The cost is a screen that stays on, which
    is the right trade for a dedicated capture host and is why it can be turned
    off with --allow-sleep.

    A no-op on anything other than Windows, and best-effort everywhere: failing
    to hold the request must never stop the capture.
    """

    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    ES_DISPLAY_REQUIRED = 0x00000002

    def __init__(self, keep_display: bool = True) -> None:
        self.keep_display = keep_display
        self._held = False

    def __enter__(self) -> "KeepAwake":
        if sys.platform != "win32":
            return self
        flags = self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED
        if self.keep_display:
            flags |= self.ES_DISPLAY_REQUIRED
        try:
            import ctypes

            # Returns the previous state, or 0 on failure.
            if ctypes.windll.kernel32.SetThreadExecutionState(flags):
                self._held = True
                # ASCII only: the log is read through PowerShell, which renders
                # non-ASCII as mojibake and makes a diagnostic harder to read.
                log.info("holding power request (system%s): this machine will not "
                         "enter Modern Standby while archiving",
                         " + display" if self.keep_display else "")
            else:
                log.warning("SetThreadExecutionState refused; on a Modern Standby "
                            "machine capture may stop when the display sleeps")
        except Exception as exc:  # pragma: no cover - platform specific
            log.warning("could not hold a power request (%s); "
                        "set the display timeout to Never as a fallback", exc)
        return self

    def __exit__(self, *_exc) -> None:
        if not self._held:
            return
        try:
            import ctypes

            ctypes.windll.kernel32.SetThreadExecutionState(self.ES_CONTINUOUS)
            log.info("released power request")
        except Exception:  # pragma: no cover - platform specific
            pass


def run(feeds: list[str], interval_s: int, out_root: Path, once: bool = False,
        keep_awake: bool = True) -> int:
    session = _session()

    def _handle(signum, _frame):
        raise Stop(f"signal {signum}")

    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)

    polls = 0
    written = 0
    consecutive_errors = {f: 0 for f in feeds}

    log.info("archiving %s every %ss -> %s", ", ".join(feeds), interval_s, out_root)
    # Only for the long-running loop. A --once smoke test does not need to
    # fight the power manager, and should not leave the display pinned on.
    with KeepAwake() if (keep_awake and not once) else contextlib.nullcontext():
        try:
            while True:
                started = time.monotonic()
                for feed in feeds:
                    res = poll_feed(session, feed, RT_ENDPOINTS[feed], out_root)
                    if res.error:
                        consecutive_errors[feed] += 1
                        # Quiet down a persistently broken feed so the log stays
                        # readable, but never stop trying -- outages end.
                        if consecutive_errors[feed] <= 3 or consecutive_errors[feed] % 30 == 0:
                            log.warning(
                                "%s failed (%dx): %s", feed, consecutive_errors[feed], res.error
                            )
                    else:
                        consecutive_errors[feed] = 0
                        if res.rows:
                            written += 1
                            log.info("%s %d rows -> %s", feed, res.rows, res.path.name)
                polls += 1
                if once:
                    break
                time.sleep(max(0.0, interval_s - (time.monotonic() - started)))
        except Stop as exc:
            log.info("stopping (%s)", exc)

    log.info("done: %d poll cycles, %d files written", polls, written)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument(
        "--feeds",
        default="vehicle_positions,trip_updates,service_alerts",
        help="comma-separated: vehicle_positions, trip_updates, service_alerts, transitview",
    )
    p.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_S)
    p.add_argument("--out", type=Path, default=RAW_DIR)
    p.add_argument("--once", action="store_true", help="single poll then exit (smoke test)")
    p.add_argument(
        "--allow-sleep", action="store_true",
        help="do not hold a Windows power request. The default holds one, because "
             "on a Modern Standby laptop the display timeout puts the machine into "
             "S0 standby and Windows suspends the archiver without killing it or "
             "logging anything. Pass this when running somewhere that must be free "
             "to sleep, and accept the gaps.",
    )
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
    )

    feeds = [f.strip() for f in args.feeds.split(",") if f.strip()]
    unknown = [f for f in feeds if f not in RT_ENDPOINTS]
    if unknown:
        p.error(f"unknown feeds: {unknown}. known: {sorted(RT_ENDPOINTS)}")

    return run(feeds, args.interval, args.out, once=args.once,
               keep_awake=not args.allow_sleep)


if __name__ == "__main__":
    raise SystemExit(main())
