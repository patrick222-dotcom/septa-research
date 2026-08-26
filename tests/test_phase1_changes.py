"""The Phase 1 record must agree with the constants the analysis reads.

`data/phase1_changes.json` is a snapshot of what SEPTA published, and
`config.py` carries the parts the analysis code needs inline. Two copies of the
same fact drift, and the drift is silent: an eliminated route missing from one
of them produces a before/after result that is wrong rather than absent. These
tests are the tie.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import (  # noqa: E402
    NBN_PHASES,
    PHASE1_CHANGES_PATH,
    PHASE1_CUTOVER_DEFAULT,
    PHASE1_TREATED,
    phase1_cutover,
)


@pytest.fixture(scope="module")
def record() -> dict:
    return json.loads(PHASE1_CHANGES_PATH.read_text())


def types(record: dict, kind: str) -> list[str]:
    return [c["route"] for c in record["changes"] if kind in c["change_types"]]


def test_eliminations_match_the_phase_list(record):
    """NBN_PHASES drives the archiver's coverage check; a mismatch means it is
    watching for routes the change did not touch, or missing ones it did."""
    assert sorted(types(record, "discontinued")) == sorted(NBN_PHASES["2026-08"])


def test_headline_counts_match_septas_own(record):
    """SEPTA said two new routes, six extensions, seven eliminations. If the
    parsed table disagrees, the parse dropped or duplicated a row."""
    h = record["headline_counts"]
    assert len(types(record, "new")) == h["new_routes"] == 2
    assert len(types(record, "extended")) == h["extensions"] == 6
    assert len(types(record, "discontinued")) == h["eliminations"] == 7
    assert len(record["changes"]) == h["routes_listed_in_change_table"]


def test_treated_set_is_every_listed_route(record):
    """The control group is built as the complement of this set. Anything
    missing here becomes a 'control' route that was in fact treated."""
    assert sorted(PHASE1_TREATED) == sorted(c["route"] for c in record["changes"])


def test_discontinued_is_exclusive(record):
    """A discontinued route cannot also be extended. Route 106's description
    mentions the *extended Route 105*, which is exactly how a naive keyword
    classifier mislabels it."""
    for route in types(record, "discontinued"):
        (c,) = [x for x in record["changes"] if x["route"] == route]
        assert c["change_types"] == ["discontinued"], route


def test_cutover_dates_are_per_route(record):
    """Phase 1 landed on two dates. A single timestamp mislabels a day of
    Route 105 and Route 106 service."""
    for c in record["changes"]:
        assert phase1_cutover(c["route"]) == c["effective"], c["route"]
    assert {c["effective"] for c in record["changes"]} == {"2026-08-23", "2026-08-24"}
    assert phase1_cutover("35") == PHASE1_CUTOVER_DEFAULT


def test_unknown_route_gets_the_default_cutover():
    assert phase1_cutover("999") == PHASE1_CUTOVER_DEFAULT


def test_route_78_has_no_stated_alternative(record):
    """Recorded because it is the one elimination SEPTA names no replacement
    for. If a future edit fills it in, this test should fail and the claim in
    docs/phase1-cutover.md needs rewriting."""
    (c,) = [x for x in record["changes"] if x["route"] == "78"]
    assert c["septa_stated_alternatives"] == []


def test_eliminated_routes_have_no_post_cutover_schedule(record):
    """Independent check on the change table: SEPTA published a schedule PDF
    for every route still running. An eliminated route appearing here would
    mean the elimination did not happen as described."""
    roster = record["post_cutover_schedule_roster"]
    published = {
        r["route"].upper()
        for date in ("2026-08-23", "2026-08-24")
        for r in roster[date]
    }
    assert not published & {r.upper() for r in types(record, "discontinued")}
    for route in types(record, "new"):
        assert route in published, route


def test_every_change_carries_a_description_and_a_known_type(record):
    known = {
        "discontinued", "new", "extended", "shortened", "realigned",
        "frequency_increase", "frequency_decrease", "span_reduction",
    }
    for c in record["changes"]:
        assert c["description"].strip()
        assert c["change_types"]
        assert set(c["change_types"]) <= known, c
