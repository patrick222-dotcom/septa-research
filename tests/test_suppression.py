"""Validate the suppression index against synthetic data with a planted signal.

We simulate a world where we KNOW the truth: demand is generated from land use,
then service quality suppresses observed boardings at some stops. A correct
implementation should recover the suppressed stops and not flag the others.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.suppression import (  # noqa: E402
    FEATURES,
    fit_demand_model,
    score_suppression,
    summarize,
)

RNG = np.random.default_rng(20260803)


def _synthetic_stops(n: int = 600, suppressed_frac: float = 0.15) -> pd.DataFrame:
    """Build stops where true demand depends only on land use.

    Well-served stops realize their demand. A planted subset of underserved
    stops has demand suppressed by 70%, which is what we want detected.
    """
    df = pd.DataFrame(
        {
            "stop_id": [f"S{i:04d}" for i in range(n)],
            "pop_density": RNG.lognormal(9.0, 0.6, n),
            "job_density": RNG.lognormal(8.0, 1.0, n),
            "zero_car_share": RNG.beta(2, 5, n),
            "low_income_share": RNG.beta(2, 4, n),
            "lowwage_job_share": RNG.beta(2, 6, n),
        }
    )

    # True demand: log-linear in the same form the model assumes.
    log_demand = (
        1.2
        + 0.45 * np.log1p(df["pop_density"])
        + 0.25 * np.log1p(df["job_density"])
        + 1.8 * df["zero_car_share"]
        + 0.9 * df["low_income_share"]
        + 0.5 * df["lowwage_job_share"]
        + RNG.normal(0, 0.25, n)
    )
    true_demand = np.expm1(log_demand)

    # 60% of stops are well served and realize demand.
    well_served = RNG.random(n) < 0.60
    df["trips_per_day"] = np.where(well_served, RNG.integers(60, 180, n), RNG.integers(8, 55, n))
    df["span_hours"] = np.where(well_served, RNG.uniform(15, 20, n), RNG.uniform(6, 14, n))

    # Among the underserved, plant a suppressed subset.
    suppressed = (~well_served) & (RNG.random(n) < suppressed_frac / (1 - 0.60))
    factor = np.where(suppressed, 0.30, 1.0)
    df["boardings"] = np.maximum(true_demand * factor, 0).round()

    df["is_suppressed_truth"] = suppressed
    return df


def test_fit_recovers_known_coefficients():
    df = _synthetic_stops(n=800)
    fit = fit_demand_model(df)

    assert fit.r2 > 0.7, f"expected a strong fit on clean synthetic data, got {fit.r2}"
    # Signs and rough magnitudes of the planted coefficients.
    assert fit.coefficients["pop_density"] == pytest.approx(0.45, abs=0.15)
    assert fit.coefficients["zero_car_share"] == pytest.approx(1.8, abs=0.6)
    assert fit.coefficients["job_density"] > 0


def test_fitting_on_all_stops_destroys_the_signal():
    """The central methodological claim, stated as a test.

    Fitting on every stop lets suppressed observations pull the curve down, so
    the index shrinks toward zero and detection degrades. This is exactly the
    circularity the module exists to avoid.
    """
    df = _synthetic_stops(n=800)

    correct = score_suppression(df, fit_demand_model(df))
    # min_trips=0 => "fit on everything", the naive approach.
    naive = score_suppression(df, fit_demand_model(df, min_trips=0, min_span=0))

    truth = df["is_suppressed_truth"]
    correct_gap = (
        correct.loc[truth, "suppression_index"].mean()
        - correct.loc[~truth, "suppression_index"].mean()
    )
    naive_gap = (
        naive.loc[truth, "suppression_index"].mean()
        - naive.loc[~truth, "suppression_index"].mean()
    )

    assert correct_gap > naive_gap, (
        f"held-out fit should separate suppressed stops better "
        f"(correct={correct_gap:.3f} vs naive={naive_gap:.3f})"
    )


def test_suppressed_stops_score_higher():
    df = _synthetic_stops(n=800)
    scored = score_suppression(df, fit_demand_model(df))

    truth = df["is_suppressed_truth"]
    assert truth.sum() > 20, "need a reasonable planted sample"
    assert (
        scored.loc[truth, "suppression_index"].mean()
        > scored.loc[~truth, "suppression_index"].mean() + 0.5
    )


def test_candidates_have_useful_precision_and_recall():
    df = _synthetic_stops(n=800)
    scored = score_suppression(df, fit_demand_model(df))

    truth = scored["is_suppressed_truth"]
    flagged = scored["is_candidate"]
    tp = int((truth & flagged).sum())

    recall = tp / max(int(truth.sum()), 1)
    precision = tp / max(int(flagged.sum()), 1)
    assert recall > 0.6, f"recall too low: {recall:.2f}"
    assert precision > 0.4, f"precision too low: {precision:.2f}"


def test_well_served_stops_are_never_candidates():
    """By construction a candidate must be underserved -- a well-served stop
    that underperforms is a model miss, not suppression."""
    df = _synthetic_stops(n=600)
    scored = score_suppression(df, fit_demand_model(df))
    well_served = scored["trips_per_day"] >= 60
    assert not scored.loc[well_served, "is_candidate"].any()


def test_missing_features_raise_clearly():
    df = _synthetic_stops(n=300).drop(columns=["zero_car_share"])
    with pytest.raises(ValueError, match="missing feature columns"):
        fit_demand_model(df)


def test_refuses_to_fit_on_too_few_stops():
    df = _synthetic_stops(n=600)
    with pytest.raises(ValueError, match="well-served stops"):
        fit_demand_model(df, min_trips=100_000, min_span=100)


def test_summarize_returns_ranked_candidates():
    df = _synthetic_stops(n=800)
    scored = score_suppression(df, fit_demand_model(df))
    top = summarize(scored, top=10)
    assert len(top) <= 10
    assert top["suppression_index"].is_monotonic_decreasing
    assert set(FEATURES).issubset(scored.columns)
