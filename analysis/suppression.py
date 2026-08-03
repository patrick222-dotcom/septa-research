"""H1: separating "nobody wants to go there" from "the service is unusable".

THE ARGUMENT
------------
A ridership-maximizing redesign ranks routes by observed boardings. But
boardings are a function of *both* latent demand and service quality. A route
that is hourly, unreliable, and ends at 7pm will show low boardings whether or
not people want to travel there.

So "low ridership -> cut it" is circular. Cut the route, ridership falls to
zero, the decision is retroactively vindicated. The model cannot tell
suppression from absence, and it systematically resolves the ambiguity against
the places with the worst existing service -- which are not randomly
distributed.

THE FIX
-------
Fit the demand model only where service is *not* the binding constraint --
high-frequency, span-of-service stops -- then use it to predict what demand
would be everywhere else if service were adequate. Where predicted demand
greatly exceeds observed, and frequency is low, you have a suppression
candidate rather than a dead route.

    suppression_index = log1p(predicted) - log1p(observed)

Fitting on well-served stops only is the whole point. Fit on all stops and the
coefficients absorb the very service deficit you are trying to detect, and the
index collapses toward zero everywhere.

WHAT THIS IS NOT
----------------
This is not a ridership forecast. It is a screening tool that produces a ranked
list of places where the "low ridership" justification deserves scrutiny. Every
candidate needs a look at why service is poor before you claim demand exists.
Treat the output as a question list, not an answer.

Inputs
------
A stop-level table with, at minimum:
    stop_id, boardings, trips_per_day, span_hours
plus demographic/land-use columns for the stop's block group (see FEATURES).
Build it with `join_stop_demographics()` or your own crosswalk.

Usage
-----
    python -m analysis.suppression --stops data/derived/stops_enriched.parquet
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DERIVED_DIR  # noqa: E402

log = logging.getLogger("suppression")

# Predictors of latent transit demand. All are land-use / demographic --
# deliberately *no* service-quality variable, since service is the thing whose
# effect we are trying to hold out.
FEATURES = [
    "pop_density",       # people per sq mi, block group
    "job_density",       # jobs per sq mi at workplace (LODES WAC)
    "zero_car_share",    # share of households with no vehicle (ACS B08201)
    "low_income_share",  # share below ~200% poverty, or a median-income proxy
    "lowwage_job_share",  # LODES CE01: jobs paying <=$1250/mo -- off-peak shifts
]

# A stop counts as "well served" (service not binding) above these thresholds.
# Defaults are deliberately strict: better a small, clean fitting sample than a
# large one contaminated by service constraints.
WELL_SERVED_TRIPS_PER_DAY = 60   # ~ every 15 min over a 15-hour span
WELL_SERVED_SPAN_HOURS = 15


@dataclass
class FitResult:
    coefficients: pd.Series
    r2: float
    n_train: int
    features: list[str]


def _design_matrix(df: pd.DataFrame, features: list[str]) -> np.ndarray:
    """Log-transform densities, leave shares alone, prepend an intercept."""
    cols = []
    for f in features:
        v = pd.to_numeric(df[f], errors="coerce").astype(float)
        if f.endswith("_density"):
            v = np.log1p(v.clip(lower=0))
        cols.append(v.to_numpy())
    X = np.column_stack([np.ones(len(df))] + cols)
    return X


def fit_demand_model(
    stops: pd.DataFrame,
    features: list[str] | None = None,
    min_trips: int = WELL_SERVED_TRIPS_PER_DAY,
    min_span: float = WELL_SERVED_SPAN_HOURS,
) -> FitResult:
    """Fit log boardings ~ land use, on well-served stops only."""
    features = features or FEATURES
    missing = [f for f in features if f not in stops.columns]
    if missing:
        raise ValueError(f"stops table missing feature columns: {missing}")

    well_served = stops[
        (pd.to_numeric(stops["trips_per_day"], errors="coerce") >= min_trips)
        & (pd.to_numeric(stops["span_hours"], errors="coerce") >= min_span)
        & (pd.to_numeric(stops["boardings"], errors="coerce") > 0)
    ].copy()

    if len(well_served) < 10 * len(features):
        raise ValueError(
            f"only {len(well_served)} well-served stops for {len(features)} features; "
            "loosen --min-trips/--min-span or the fit will be noise"
        )

    X = _design_matrix(well_served, features)
    y = np.log1p(pd.to_numeric(well_served["boardings"], errors="coerce").to_numpy(dtype=float))

    ok = np.isfinite(X).all(axis=1) & np.isfinite(y)
    X, y = X[ok], y[ok]

    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    ss_res = float((resid**2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else float("nan")

    log.info("fit on %d well-served stops, R2=%.3f", ok.sum(), r2)
    if r2 < 0.2:
        log.warning(
            "R2 is low -- the land-use features barely explain ridership even where "
            "service is good. Treat the suppression index as weak evidence."
        )

    return FitResult(
        coefficients=pd.Series(beta, index=["intercept"] + features),
        r2=r2,
        n_train=int(ok.sum()),
        features=features,
    )


def score_suppression(stops: pd.DataFrame, fit: FitResult) -> pd.DataFrame:
    """Predict demand everywhere and score the observed shortfall."""
    out = stops.copy()
    X = _design_matrix(out, fit.features)
    log_pred = X @ fit.coefficients.to_numpy()

    out["predicted_boardings"] = np.expm1(np.clip(log_pred, 0, 12))  # cap: e^12 is absurd already
    observed = pd.to_numeric(out["boardings"], errors="coerce").fillna(0).clip(lower=0)
    out["suppression_index"] = np.log1p(out["predicted_boardings"]) - np.log1p(observed)

    trips = pd.to_numeric(out["trips_per_day"], errors="coerce")
    out["is_underserved"] = trips < WELL_SERVED_TRIPS_PER_DAY

    # A candidate is a stop the model expects to perform, that underperforms,
    # *and* that has a service-quality explanation available. Without the last
    # condition you are just listing places the model fits badly.
    out["is_candidate"] = (out["suppression_index"] > 0.5) & out["is_underserved"]
    return out


def summarize(scored: pd.DataFrame, top: int = 25) -> pd.DataFrame:
    cols = [c for c in [
        "stop_id", "stop_name", "route_ids", "boardings", "predicted_boardings",
        "trips_per_day", "span_hours", "zero_car_share", "suppression_index",
    ] if c in scored.columns]
    return (
        scored[scored["is_candidate"]]
        .sort_values("suppression_index", ascending=False)
        .head(top)[cols]
    )


def join_stop_demographics(
    stops: pd.DataFrame, block_groups, geometry_col: str = "geometry"
) -> pd.DataFrame:
    """Spatially join stops to block-group attributes.

    Optional helper -- needs geopandas. If you'd rather not take that
    dependency, precompute a stop_id -> GEOID crosswalk (the Census geocoder
    batch endpoint does this) and merge it yourself.
    """
    try:
        import geopandas as gpd
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise ImportError(
            "join_stop_demographics needs geopandas; or supply your own "
            "stop_id -> GEOID crosswalk and merge on that instead"
        ) from exc

    pts = gpd.GeoDataFrame(
        stops,
        geometry=gpd.points_from_xy(stops["stop_lon"], stops["stop_lat"]),
        crs="EPSG:4326",
    )
    bg = block_groups.to_crs("EPSG:4326")
    return gpd.sjoin(pts, bg, how="left", predicate="within").drop(columns=["index_right"])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--stops", type=Path, required=True,
                   help="stop-level parquet/csv with boardings + demographics")
    p.add_argument("--min-trips", type=int, default=WELL_SERVED_TRIPS_PER_DAY)
    p.add_argument("--min-span", type=float, default=WELL_SERVED_SPAN_HOURS)
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--out", type=Path, default=DERIVED_DIR / "suppression.parquet")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    stops = (
        pd.read_parquet(args.stops)
        if args.stops.suffix == ".parquet"
        else pd.read_csv(args.stops)
    )
    log.info("loaded %d stops", len(stops))

    fit = fit_demand_model(stops, min_trips=args.min_trips, min_span=args.min_span)
    scored = score_suppression(stops, fit)
    scored.to_parquet(args.out, index=False)

    print("\n=== demand model (fit on well-served stops only) ===")
    print(fit.coefficients.to_string())
    print(f"  R2={fit.r2:.3f} on n={fit.n_train}")

    n_cand = int(scored["is_candidate"].sum())
    print(f"\n=== {n_cand} suppression candidates of {len(scored)} stops ===")
    print(summarize(scored, args.top).to_string(index=False))
    print(f"\nwrote {args.out}")
    print("\nThese are questions, not conclusions: for each, check *why* service is "
          "thin before claiming demand exists.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
