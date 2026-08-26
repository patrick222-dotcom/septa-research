"""Deterministic change detection across every tracked data source.

WHY THIS IS NOT AN AGENT
------------------------
Checking whether a URL changed is a hash comparison. Putting a language model
in that loop costs tokens, adds latency, and makes a job that must run reliably
for months nondeterministic. So this script is plain Python with no model in
it at all.

The model's job starts *after* this one ends: this emits "these 3 sources
changed," and a separate step decides whether any of it matters. Deterministic
detection, model-driven interpretation.

State lives in `data/source_state.json`, committed to the repo, so the diff of
that file is itself an audit log of when each source moved.

Usage
-----
    python -m scripts.watch_sources --check          # report, don't write
    python -m scripts.watch_sources --update         # refresh stored state
    python -m scripts.watch_sources --format github  # for Actions summaries
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DATA_DIR, USER_AGENT  # noqa: E402

log = logging.getLogger("watch_sources")

STATE_PATH = DATA_DIR / "source_state.json"
TIMEOUT_S = 30


@dataclass
class Source:
    key: str
    url: str
    kind: str  # "http" | "git"
    why: str   # what a change here would mean for the analysis
    # Regexes removed from the body before hashing. Some pages carry a token
    # that is re-randomised on every response -- Cloudflare's email
    # obfuscation does this on septa.org -- and without stripping it the
    # source reports a change every single run, which is the same as
    # reporting nothing. Setting this also forces a body hash: an ETag on
    # such a page describes bytes we deliberately do not trust.
    strip: tuple[str, ...] = ()


# Cloudflare rewrites mailto links into a per-response random key, so the raw
# HTML of any septa.org WordPress page differs on every fetch.
CF_EMAIL_TOKENS = (r'data-cfemail="[0-9a-f]*"', r'email-protection#[0-9a-f]*')

# Ordered by how much a change would disturb the analysis.
SOURCES = [
    Source("gtfs_static", "https://github.com/septadev/GTFS.git", "git",
           "Network changed. If NBN phase routes moved, the before/after clock started."),
    Source("gtfs_rt_vehicle",
           "https://www3.septa.org/gtfsrt/septa-pa-us/Vehicle/rtVehiclePosition.pb", "http",
           "Feed liveness check. A 404 here means the archiver is silently collecting nothing."),
    # NOTE the four w's. www.septa.org is an Angular shell that returns the
    # same 9,865 bytes with the same ETag for *every* path, so watching it
    # there could only ever fire on a front-end redeploy -- Phase 1 was
    # announced, approved and implemented without it noticing. wwww.septa.org
    # is the WordPress origin and is SEPTA's own septaWPUrl, not a typo.
    Source("septa_bus_initiative", "https://wwww.septa.org/initiatives/bus/", "http",
           "The plan itself changed -- new phase dates, revised routes, withdrawn segments.",
           strip=CF_EMAIL_TOKENS),
    Source("septa_schedule_changes",
           "https://wwww.septa.org/wp-json/wp/v2/posts"
           "?slug=bus-metro-schedules&_fields=id,slug,modified_gmt", "http",
           "A service change shipped. This post is edited on the day each phase takes effect."),
    Source("ridership_dataset", "https://opendataphilly.org/datasets/septa-ridership-statistics/",
           "http", "New ridership release. A post-cuts stop-level file would settle H5."),
    Source("indego_trips", "https://opendataphilly.org/datasets/indego-bike-share-trips/", "http",
           "New bikeshare quarter -- more revealed-preference OD against parallel bus corridors."),
    Source("dvrpc_data", "https://www.dvrpc.org/transportation/modeling/data/", "http",
           "The 2026 household travel survey landing here is the single biggest unlock."),
]


def _fingerprint_http(url: str, strip: tuple[str, ...] = ()) -> tuple[str, str]:
    """Prefer ETag/Last-Modified; fall back to hashing the body.

    `strip` regexes are removed from the body before hashing, and their
    presence forces the body path -- see Source.strip.

    Returns (fingerprint, note). Never raises -- an unreachable source is a
    finding, not a crash, since these jobs run unattended.
    """
    try:
        r = requests.get(
            url, timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT}, stream=True
        )
    except Exception as exc:  # noqa: BLE001
        return f"error:{type(exc).__name__}", str(exc)[:200]

    if r.status_code >= 400:
        return f"http:{r.status_code}", f"HTTP {r.status_code}"

    if not strip:
        for header in ("ETag", "Last-Modified"):
            if val := r.headers.get(header):
                return f"{header.lower()}:{val}", f"via {header}"

    # Cap the read: some of these are large, and the first megabyte is plenty
    # to detect a meaningful change.
    body = r.raw.read(1_000_000, decode_content=True) or b""
    for pattern in strip:
        body = re.sub(pattern.encode(), b"", body)
    return f"sha256:{hashlib.sha256(body).hexdigest()[:16]}", f"hashed {len(body)}B"


def _fingerprint_git(url: str) -> tuple[str, str]:
    """HEAD commit of the default branch, without cloning."""
    try:
        out = subprocess.run(
            ["git", "ls-remote", url, "HEAD"],
            capture_output=True, text=True, timeout=TIMEOUT_S, check=True,
        ).stdout.split()
        return (f"commit:{out[0][:12]}", "via ls-remote") if out else ("error:empty", "no HEAD")
    except Exception as exc:  # noqa: BLE001
        return f"error:{type(exc).__name__}", str(exc)[:200]


def fingerprint(src: Source) -> tuple[str, str]:
    if src.kind == "git":
        return _fingerprint_git(src.url)
    return _fingerprint_http(src.url, src.strip)


def load_state(path: Path = STATE_PATH) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        log.warning("%s is corrupt; treating every source as new", path)
        return {}


def check(sources: list[Source], state: dict) -> list[dict]:
    """Compare each source against stored state. Returns one result per source."""
    results = []
    for src in sources:
        fp, note = fingerprint(src)
        prev = state.get(src.key, {}).get("fingerprint")
        is_error = fp.startswith(("error:", "http:"))
        results.append(
            {
                **asdict(src),
                "fingerprint": fp,
                "previous": prev,
                "note": note,
                # First sighting is not a change -- otherwise the first run
                # reports everything and trains you to ignore the alert.
                "changed": prev is not None and prev != fp and not is_error,
                "unreachable": is_error,
                "first_seen": prev is None,
            }
        )
    return results


def render(results: list[dict], fmt: str = "text") -> str:
    changed = [r for r in results if r["changed"]]
    broken = [r for r in results if r["unreachable"]]

    if fmt == "github":
        lines = ["## Source watch", ""]
        if not changed and not broken:
            lines.append(f"No changes across {len(results)} tracked sources.")
        if changed:
            lines += ["### Changed", ""]
            for r in changed:
                lines.append(f"- **{r['key']}** — {r['why']}")
                lines.append(f"  - `{r['previous']}` → `{r['fingerprint']}`")
        if broken:
            lines += ["", "### Unreachable", ""]
            for r in broken:
                lines.append(f"- **{r['key']}** — {r['note']} ({r['url']})")
            lines.append("")
            lines.append("An unreachable feed may mean the archiver is collecting nothing.")
        return "\n".join(lines)

    out = []
    for r in results:
        flag = "CHANGED" if r["changed"] else ("UNREACHABLE" if r["unreachable"] else "ok")
        out.append(f"[{flag:>11}] {r['key']:24s} {r['fingerprint']}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--update", action="store_true", help="write refreshed state")
    p.add_argument("--check", action="store_true", help="report only (default)")
    p.add_argument("--format", choices=["text", "github"], default="text")
    p.add_argument("--state", type=Path, default=STATE_PATH)
    p.add_argument(
        "--fail-on-change", action="store_true",
        help="exit 1 when something changed, so a workflow step can branch on it",
    )
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    state = load_state(args.state)
    results = check(SOURCES, state)
    print(render(results, args.format))

    if args.update:
        args.state.parent.mkdir(parents=True, exist_ok=True)
        # On an unreachable source, carry the PREVIOUS fingerprint forward.
        # Two ways to get this wrong, both of which silently lose the next real
        # change: persist the error (it becomes the new baseline), or drop the
        # key (the source looks first-seen next run). Keep the last good value.
        merged = dict(state)
        for r in results:
            if r["unreachable"]:
                log.warning("%s unreachable (%s); keeping last known fingerprint",
                            r["key"], r["note"])
                continue
            merged[r["key"]] = {"fingerprint": r["fingerprint"], "url": r["url"]}

        args.state.parent.mkdir(parents=True, exist_ok=True)
        args.state.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n")
        log.info("state written to %s", args.state)

    if args.fail_on_change and any(r["changed"] for r in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
