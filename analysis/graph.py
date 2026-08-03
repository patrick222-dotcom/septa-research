"""Export the network as nodes and edges, and measure its structure.

ON THE GRAPH QUESTION
---------------------
Yes to the data structure. A transit network *is* a graph — stops are nodes,
scheduled movements between consecutive stops are edges — and representing it
that way is correct independent of what you later run on it. It makes routing,
transfer analysis, and redundancy questions natural instead of awkward, and
those questions are the ones the redesign turns on.

BE MORE CAREFUL ABOUT THE NEURAL PART
-------------------------------------
A GNN is a different decision from a graph schema, and three things argue
against it *for this project specifically*:

1. **It would concede the argument.** The case here is that the redesign relied
   on a model whose reasoning could not be inspected or falsified from outside.
   Answering with a less interpretable model hands that objection back. "Our
   embedding says cut Route 1" is strictly worse rhetoric than "here are the
   twelve segments burning 40,000 bus-hours a year."

2. **It would inherit the exact circularity H1 exists to break.** Train on
   observed ridership over the current network and the model learns that
   low-service stops have low ridership — the suppression signal becomes a
   feature, not an artifact. Then use it to score a *hypothetical* network and
   it will confidently reproduce the bias. This is not a tuning problem; the
   training data cannot distinguish the two cases (see `suppression.py`).

3. **The sample is one city, one network, a few thousand nodes.** That is small
   for a GNN and there is no held-out network to validate against. Cross-city
   transfer runs into the fact that Philadelphia's street grid, density, and
   fare policy are the confounders you actually care about.

**Where a GNN would genuinely earn its place** is link prediction on a
*counterfactual* graph — "which OD pairs should have direct service that do
not" — trained across many agencies with an explicit causal treatment of
service level. That is a real research project, not a step in this one. Build
it after the descriptive case is published and holds up, not before.

So: build the graph, compute structure, publish numbers a reader can check.
The node/edge tables here are the substrate either way — nothing is wasted if
you later decide the neural part is worth it.

WHAT THE STRUCTURE ALREADY TELLS YOU
------------------------------------
Without any learning at all:
  - **degree** — how many distinct places a stop connects to directly
  - **routes_serving** — a stop on six routes is a de facto transfer hub whether
    or not it is labeled one
  - **betweenness** (needs networkx) — stops that sit on many shortest paths are
    structurally load-bearing. Cutting a high-betweenness stop fragments the
    network far beyond its own boardings, which is precisely what a
    boardings-ranked cut list cannot see.

That last point is a direct, checkable critique of the redesign's method, and it
needs no model.

Usage
-----
    python -m analysis.graph --gtfs data/raw/gtfs_static
    python -m analysis.graph --gtfs data/raw/gtfs_static --top 20
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis.speed import build_segments, load_gtfs  # noqa: E402
from config import DERIVED_DIR  # noqa: E402

log = logging.getLogger("graph")


def build_edges(seg: pd.DataFrame) -> pd.DataFrame:
    """One row per directed (from_stop, to_stop) pair, aggregated over trips.

    `trips_per_day` is the edge weight that matters operationally: an edge
    carrying 200 trips is a trunk, one carrying 3 is a coverage tail.
    """
    if seg.empty:
        return pd.DataFrame(columns=["from_stop_id", "to_stop_id", "trips_per_day",
                                     "routes", "n_routes", "dist_mi", "median_mph"])
    edges = (
        seg.groupby(["from_stop_id", "to_stop_id"], dropna=False)
        .agg(
            trips_per_day=("trip_id", "nunique"),
            routes=("route_short_name", lambda s: sorted(set(s.dropna()))),
            dist_mi=("dist_mi", "median"),
            median_mph=("mph", "median"),
        )
        .reset_index()
    )
    edges["n_routes"] = edges["routes"].str.len()
    return edges


def build_nodes(seg: pd.DataFrame, gtfs: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per stop that participates in at least one edge."""
    if seg.empty:
        return pd.DataFrame(columns=["stop_id", "stop_name", "lat", "lon",
                                     "out_degree", "in_degree", "routes_serving",
                                     "trips_per_day"])
    out_deg = seg.groupby("from_stop_id")["to_stop_id"].nunique().rename("out_degree")
    in_deg = seg.groupby("to_stop_id")["from_stop_id"].nunique().rename("in_degree")
    trips = seg.groupby("from_stop_id")["trip_id"].nunique().rename("trips_per_day")
    routes = (
        seg.groupby("from_stop_id")["route_short_name"]
        .agg(lambda s: sorted(set(s.dropna())))
        .rename("routes")
    )

    stops = gtfs["stops"].copy()
    stops["lat"] = pd.to_numeric(stops["stop_lat"], errors="coerce")
    stops["lon"] = pd.to_numeric(stops["stop_lon"], errors="coerce")
    nodes = stops.set_index("stop_id")[["stop_name", "lat", "lon"]]

    # The joined Series are indexed by from_stop_id/to_stop_id, which would
    # otherwise rename the result index and lose `stop_id` on reset_index().
    for s in (out_deg, in_deg, trips, routes):
        s.index.name = "stop_id"
    nodes.index.name = "stop_id"

    # The node set is every stop touching an edge — union, not intersection.
    # An inner join would drop route origins (no in-edges) and terminals (no
    # out-edges), which are precisely the stops a cut list acts on.
    participating = pd.Index(
        sorted(set(seg["from_stop_id"]) | set(seg["to_stop_id"])), name="stop_id"
    )
    nodes = nodes.reindex(participating).join([out_deg, in_deg, trips, routes], how="left")
    nodes["out_degree"] = nodes["out_degree"].fillna(0).astype(int)
    nodes["in_degree"] = nodes["in_degree"].fillna(0).astype(int)
    nodes["trips_per_day"] = nodes["trips_per_day"].fillna(0).astype(int)
    nodes["routes"] = nodes["routes"].apply(lambda v: v if isinstance(v, list) else [])
    nodes["routes_serving"] = nodes["routes"].str.len()
    return nodes.reset_index()


def add_betweenness(nodes: pd.DataFrame, edges: pd.DataFrame, k: int | None = 300) -> pd.DataFrame:
    """Approximate betweenness centrality, if networkx is installed.

    Sampled (k pivots) because exact betweenness is O(V*E) and a full bus
    network is large enough to matter. Optional by design — the node/edge export
    is the deliverable; this is a bonus metric.
    """
    try:
        import networkx as nx
    except ImportError:
        log.info("networkx not installed — skipping betweenness "
                 "(pip install networkx to enable)")
        nodes["betweenness"] = pd.NA
        return nodes

    g = nx.DiGraph()
    for r in edges.itertuples(index=False):
        # Weight by travel time, not hop count: a shortest path through a
        # crawling segment is not short for a rider.
        w = r.dist_mi / max(r.median_mph, 1.0)
        g.add_edge(r.from_stop_id, r.to_stop_id, weight=w)

    kk = None if k is None or g.number_of_nodes() <= k else k
    bc = nx.betweenness_centrality(g, k=kk, weight="weight", seed=1)
    nodes["betweenness"] = nodes["stop_id"].map(bc).fillna(0.0)
    log.info("betweenness computed over %d nodes (k=%s)", g.number_of_nodes(), kk or "exact")
    return nodes


def structural_summary(nodes: pd.DataFrame, edges: pd.DataFrame) -> dict:
    return {
        "nodes": len(nodes),
        "edges": len(edges),
        "mean_out_degree": float(nodes["out_degree"].mean()) if len(nodes) else 0.0,
        "hub_stops_3plus_routes": int((nodes["routes_serving"] >= 3).sum()),
        "single_route_stops": int((nodes["routes_serving"] == 1).sum()),
        "edges_served_by_one_route": int((edges["n_routes"] == 1).sum()),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--gtfs", type=Path, required=True)
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--no-betweenness", action="store_true")
    p.add_argument("--out", type=Path, default=DERIVED_DIR)
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    gtfs = load_gtfs(args.gtfs)
    seg = build_segments(gtfs)
    edges = build_edges(seg)
    nodes = build_nodes(seg, gtfs)
    if not args.no_betweenness:
        nodes = add_betweenness(nodes, edges)

    args.out.mkdir(parents=True, exist_ok=True)
    # Lists don't round-trip through CSV cleanly; parquet keeps them as lists.
    nodes.to_parquet(args.out / "graph_nodes.parquet", index=False)
    edges.to_parquet(args.out / "graph_edges.parquet", index=False)

    print("\n=== network structure ===")
    for k, v in structural_summary(nodes, edges).items():
        print(f"  {k:28s} {v:,.2f}" if isinstance(v, float) else f"  {k:28s} {v:,}")

    if "betweenness" in nodes and nodes["betweenness"].notna().any():
        print(f"\n=== top {args.top} structurally load-bearing stops ===")
        print("(high betweenness + low boardings is the blind spot in a "
              "boardings-ranked cut list)")
        cols = ["stop_id", "stop_name", "routes_serving", "out_degree", "betweenness"]
        print(nodes.nlargest(args.top, "betweenness")[cols].to_string(index=False))

    print(f"\nwrote {args.out/'graph_nodes.parquet'} and {args.out/'graph_edges.parquet'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
