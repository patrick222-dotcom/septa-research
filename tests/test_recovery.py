"""Validate the recovery analysis against data with a planted effect.

The point is that the module must be able to *refute* the hypothesis, not only
confirm it — so there are tests for both a damaged world and a healthy one.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.recovery import (  # noqa: E402
    compute_recovery,
    interpret,
    normalize_route,
    overlap_report,
    route_totals,
)
from config import ELIMINATED_2025, NBN_PHASES  # noqa: E402


def _ridership(cut_recovery: float, baseline_recovery: float = 0.80) -> pd.DataFrame:
    """Every NBN/2025 route plus never-cut controls, with a planted recovery gap.

    baseline_recovery models the system-wide 2025 shock (fares +21.5%, service
    -20%); cut_recovery is what the eliminated routes managed.
    """
    cut = [str(r) for r in ELIMINATED_2025]
    never = [f"N{i}" for i in range(20)]
    rows = []
    for i, r in enumerate(cut):
        pre = 1000 + i * 10
        rows += [{"route": r, "period": "pre", "boardings": pre},
                 {"route": r, "period": "post", "boardings": pre * cut_recovery}]
    for i, r in enumerate(never):
        pre = 1200 + i * 10
        rows += [{"route": r, "period": "pre", "boardings": pre},
                 {"route": r, "period": "post", "boardings": pre * baseline_recovery}]
    return pd.DataFrame(rows)


# ------------------------------------------------------------- overlap


def test_overlap_is_total_for_phase_one():
    """The finding that motivates the module: every Phase-1 route was already
    cut in 2025. If this ever fails, the argument needs revisiting."""
    rep = overlap_report()
    p1 = rep["by_phase"]["2026-08"]
    assert p1["share"] == 1.0
    assert set(p1["previously_cut"]) == {"35", "47M", "62", "78", "80", "89", "106"}


def test_overlap_counts_are_consistent():
    rep = overlap_report()
    assert rep["n_in_both"] <= min(rep["n_cut_2025"], rep["n_nbn_eliminated"])
    assert 0 <= rep["share_of_nbn_previously_cut"] <= 1


@pytest.mark.parametrize("raw,want", [("35", "35"), (" 35 ", "35"), (35, "35"),
                                      (35.0, "35"), ("47m", "47M"),
                                      ("blvd dir", "BLVD DIR")])
def test_route_normalization(raw, want):
    """Route ids arrive as ints, floats, and mixed case; a silent mismatch here
    would quietly drop routes from the join and understate the overlap."""
    assert normalize_route(raw) == want


# ------------------------------------------------------------ recovery


def test_damaged_routes_are_detected():
    df, stats = compute_recovery(_ridership(cut_recovery=0.50), "pre", "post")
    assert stats["baseline_recovery_never_cut"] == pytest.approx(0.80, abs=0.01)
    # 0.50 / 0.80 = 0.625
    assert stats["median_relative_recovery_cut"] == pytest.approx(0.625, abs=0.02)
    assert stats["n_damaged"] > 0
    assert "circular" in interpret(stats)


def test_healthy_recovery_refutes_the_hypothesis():
    """If cut routes bounced back like everything else, the module must say the
    hypothesis is not supported rather than hedging toward the desired answer."""
    df, stats = compute_recovery(_ridership(cut_recovery=0.80), "pre", "post")
    assert stats["median_relative_recovery_cut"] == pytest.approx(1.0, abs=0.02)
    assert stats["n_damaged"] == 0
    assert "NOT supported" in interpret(stats)


def test_baseline_excludes_cut_routes():
    """The baseline is the counterfactual; contaminating it with cut routes
    would drag it down and mask the very effect being measured."""
    _, damaged = compute_recovery(_ridership(cut_recovery=0.20), "pre", "post")
    _, healthy = compute_recovery(_ridership(cut_recovery=0.95), "pre", "post")
    assert damaged["baseline_recovery_never_cut"] == pytest.approx(
        healthy["baseline_recovery_never_cut"], abs=1e-6
    )


def test_system_wide_shock_does_not_register_as_damage():
    """Everything falling equally is a system shock, not route-specific damage."""
    df, stats = compute_recovery(
        _ridership(cut_recovery=0.40, baseline_recovery=0.40), "pre", "post"
    )
    assert stats["median_relative_recovery_cut"] == pytest.approx(1.0, abs=0.02)
    assert stats["n_damaged"] == 0


def test_nbn_routes_are_flagged():
    df, _ = compute_recovery(_ridership(0.5), "pre", "post")
    p1 = {"35", "47M", "62", "78", "80", "89", "106"}
    assert p1.issubset(set(df[df["nbn_eliminated"]].index))
    assert df.loc["35", "was_cut_2025"]


def test_tiny_routes_are_excluded():
    rid = _ridership(0.5)
    rid = pd.concat([rid, pd.DataFrame([
        {"route": "TINY", "period": "pre", "boardings": 3},
        {"route": "TINY", "period": "post", "boardings": 1},
    ])])
    df, _ = compute_recovery(rid, "pre", "post", min_pre_boardings=50)
    assert "TINY" not in df.index


def test_results_are_sorted_worst_first():
    df, _ = compute_recovery(_ridership(0.5), "pre", "post")
    assert df["relative_recovery"].is_monotonic_increasing


# -------------------------------------------------------------- errors


def test_missing_period_lists_what_is_available():
    with pytest.raises(ValueError, match="available"):
        route_totals(_ridership(0.5), "fall1999")


def test_missing_column_is_named():
    with pytest.raises(ValueError, match="boardings"):
        route_totals(pd.DataFrame({"route": ["1"], "period": ["pre"]}), "pre")


def test_no_baseline_routes_raises():
    """All-cut data cannot produce a counterfactual, and silently returning
    ratios of 1.0 would be worse than failing."""
    cut_only = _ridership(0.5)
    cut_only = cut_only[~cut_only["route"].astype(str).str.startswith("N")]
    with pytest.raises(ValueError, match="never-cut"):
        compute_recovery(cut_only, "pre", "post")


def test_interpret_handles_no_matching_routes():
    assert "route ids match" in interpret(
        {"median_relative_recovery_cut_and_nbn": float("nan")}
    )
