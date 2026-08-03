"""Validate change detection logic without touching the network.

The failure mode that matters: a transient outage being written into state as
the new baseline, which silently swallows the *real* change when it lands.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.watch_sources import Source, check, load_state, main, render  # noqa: E402

S1 = Source("alpha", "https://example.com/a", "http", "why alpha matters")
S2 = Source("beta", "https://example.com/b", "http", "why beta matters")


@pytest.fixture
def fp(monkeypatch):
    """Control fingerprints per source key.

    Also swaps SOURCES for the test pair, since main() reads the module-level
    list -- otherwise these assertions would run against the six real sources.
    """
    table: dict[str, tuple[str, str]] = {}

    def fake(src):
        return table.get(src.key, ("sha256:default", "stub"))

    monkeypatch.setattr("scripts.watch_sources.fingerprint", fake)
    monkeypatch.setattr("scripts.watch_sources.SOURCES", [S1, S2])
    return table


def test_first_sighting_is_not_a_change(fp):
    """Otherwise run #1 reports everything and you learn to ignore the alert."""
    fp["alpha"] = ("sha256:aaa", "stub")
    (r,) = check([S1], state={})
    assert r["first_seen"] and not r["changed"]


def test_same_fingerprint_is_quiet(fp):
    fp["alpha"] = ("sha256:aaa", "stub")
    (r,) = check([S1], {"alpha": {"fingerprint": "sha256:aaa"}})
    assert not r["changed"] and not r["first_seen"]


def test_different_fingerprint_is_a_change(fp):
    fp["alpha"] = ("sha256:bbb", "stub")
    (r,) = check([S1], {"alpha": {"fingerprint": "sha256:aaa"}})
    assert r["changed"] and r["previous"] == "sha256:aaa"


@pytest.mark.parametrize("bad", ["error:ConnectionError", "http:503", "http:404"])
def test_errors_are_not_reported_as_changes(fp, bad):
    """A 503 is an outage, not a data update. Conflating them cries wolf."""
    fp["alpha"] = (bad, "boom")
    (r,) = check([S1], {"alpha": {"fingerprint": "sha256:aaa"}})
    assert r["unreachable"] and not r["changed"]


def test_error_never_overwrites_stored_state(tmp_path, fp, capsys):
    """The critical one: if an outage were persisted, the next *real* change
    would compare against the error and go unnoticed forever."""
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"alpha": {"fingerprint": "sha256:good"}}))

    fp["alpha"] = ("error:Timeout", "down")
    main(["--update", "--state", str(state_file)])

    assert load_state(state_file)["alpha"]["fingerprint"] == "sha256:good"

    # Recovery with genuinely new content must now register as a change.
    fp["alpha"] = ("sha256:new", "stub")
    (r,) = check([S1], load_state(state_file))
    assert r["changed"]


def test_update_persists_good_fingerprints(tmp_path, fp):
    state_file = tmp_path / "state.json"
    fp["alpha"], fp["beta"] = ("sha256:a1", "s"), ("sha256:b1", "s")
    main(["--update", "--state", str(state_file)])

    saved = load_state(state_file)
    assert saved["alpha"]["fingerprint"] == "sha256:a1"
    assert saved["beta"]["fingerprint"] == "sha256:b1"


def test_corrupt_state_degrades_to_first_run(tmp_path):
    bad = tmp_path / "state.json"
    bad.write_text("{not json")
    assert load_state(bad) == {}


def test_fail_on_change_exit_codes(tmp_path, fp):
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"alpha": {"fingerprint": "sha256:old"}}))

    fp["alpha"] = ("sha256:old", "s")
    assert main(["--check", "--fail-on-change", "--state", str(state_file)]) == 0

    fp["alpha"] = ("sha256:new", "s")
    assert main(["--check", "--fail-on-change", "--state", str(state_file)]) == 1


def test_github_format_explains_why_it_matters(fp, capsys):
    """The report has to carry the 'so what' -- a bare hash diff is unreadable
    six weeks later."""
    fp["alpha"] = ("sha256:new", "s")
    results = check([S1], {"alpha": {"fingerprint": "sha256:old"}})
    body = render(results, "github")
    assert "why alpha matters" in body
    assert "sha256:old" in body and "sha256:new" in body


def test_github_format_reports_quiet_runs(fp):
    fp["alpha"] = ("sha256:same", "s")
    results = check([S1], {"alpha": {"fingerprint": "sha256:same"}})
    assert "No changes" in render(results, "github")


def test_unreachable_feed_is_surfaced_prominently(fp):
    """A dead RT endpoint means the archiver is writing nothing -- worse than
    a missed update, and it must not be buried."""
    fp["alpha"] = ("http:404", "HTTP 404")
    body = render(check([S1], {"alpha": {"fingerprint": "sha256:old"}}), "github")
    assert "Unreachable" in body and "archiver" in body
