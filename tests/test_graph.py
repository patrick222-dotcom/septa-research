"""Validate the node/edge export on a network whose structure we know.

Uses the same two-route crossing topology as the router tests: route A and
route B share exactly one stop, X, so X must come out as the load-bearing node.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.graph import (  # noqa: E402
    add_betweenness,
    build_edges,
    build_nodes,
    structural_summary,
)
from analysis.speed import build_segments, load_gtfs  # noqa: E402

LAT0, LON0 = 39.95, -75.17


def _toy_gtfs(tmp: Path) -> Path:
    """A0-A1-X-A2-A3 (route A) crossing B0-B1-X-B2-B3 (route B) at X."""
    d = tmp / "gtfs"
    d.mkdir(parents=True, exist_ok=True)

    stops = []
    for i, off in enumerate([-0.04, -0.02, 0.02, 0.04]):
        stops.append({"stop_id": f"A{i}", "stop_name": f"A{i}",
                      "stop_lat": LAT0, "stop_lon": LON0 + off})
        stops.append({"stop_id": f"B{i}", "stop_name": f"B{i}",
                      "stop_lat": LAT0 + off, "stop_lon": LON0})
    stops.append({"stop_id": "X", "stop_name": "Crossing", "stop_lat": LAT0, "stop_lon": LON0})

    routes = [{"route_id": "RA", "route_short_name": "A", "route_type": "3"},
              {"route_id": "RB", "route_short_name": "B", "route_type": "3"}]
    order = {"RA": ["A0", "A1", "X", "A2", "A3"], "RB": ["B0", "B1", "X", "B2", "B3"]}

    trips, stop_times = [], []
    for route_id, seq in order.items():
        for t in range(6):
            tid = f"{route_id}-{t}"
            trips.append({"trip_id": tid, "route_id": route_id,
                          "service_id": "wk", "direction_id": "0"})
            sec = 8 * 3600 + t * 900
            for i, sid in enumerate(seq):
                stop_times.append({
                    "trip_id": tid,
                    "arrival_time": f"{sec//3600:02d}:{(sec%3600)//60:02d}:{sec%60:02d}",
                    "departure_time": f"{sec//3600:02d}:{(sec%3600)//60:02d}:{sec%60:02d}",
                    "stop_id": sid, "stop_sequence": str(i + 1)})
                sec += 240

    for name, rows in [("stops", stops), ("routes", routes),
                       ("trips", trips), ("stop_times", stop_times)]:
        pd.DataFrame(rows).to_csv(d / f"{name}.txt", index=False)
    return d


@pytest.fixture(scope="module")
def net(tmp_path_factory):
    gtfs = load_gtfs(_toy_gtfs(tmp_path_factory.mktemp("g")))
    seg = build_segments(gtfs)
    return gtfs, seg, build_edges(seg), build_nodes(seg, gtfs)


def test_edges_are_directed_and_deduplicated(net):
    _, _, edges, _ = net
    # 4 segments per route x 2 routes = 8 directed edges, each from 6 trips.
    assert len(edges) == 8
    assert (edges["trips_per_day"] == 6).all()
    assert not edges.duplicated(subset=["from_stop_id", "to_stop_id"]).any()


def test_edge_carries_its_serving_routes(net):
    _, _, edges, _ = net
    e = edges.set_index(["from_stop_id", "to_stop_id"])
    assert e.loc[("A1", "X"), "routes"] == ["A"]
    assert e.loc[("B1", "X"), "routes"] == ["B"]
    assert (edges["n_routes"] == 1).all()  # no shared segments in this toy net


def test_crossing_stop_serves_both_routes(net):
    _, _, _, nodes = net
    x = nodes.set_index("stop_id").loc["X"]
    assert sorted(x["routes"]) == ["A", "B"]
    assert x["routes_serving"] == 2
    # X departs toward A2 and B2, so out-degree 2; arrives from A1 and B1.
    assert x["out_degree"] == 2 and x["in_degree"] == 2


def test_terminal_stops_have_no_outbound_edge(net):
    _, _, _, nodes = net
    idx = nodes.set_index("stop_id")
    # A3/B3 are last on their route: they appear only as edge destinations.
    assert "A3" not in idx.index or idx.loc["A3", "out_degree"] == 0
    assert idx.loc["A0", "out_degree"] == 1


def test_betweenness_identifies_the_crossing(net):
    _, _, edges, nodes = net
    pytest.importorskip("networkx")
    scored = add_betweenness(nodes.copy(), edges, k=None)
    top = scored.nlargest(1, "betweenness").iloc[0]
    assert top["stop_id"] == "X", "the only shared stop must be most between"
    assert top["betweenness"] > 0


def test_betweenness_degrades_gracefully_without_networkx(net, monkeypatch):
    """The node/edge export is the deliverable; betweenness is a bonus and must
    not take the run down when the optional dep is missing."""
    _, _, edges, nodes = net
    import builtins

    real_import = builtins.__import__

    def blocked(name, *a, **k):
        if name == "networkx":
            raise ImportError("blocked for test")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", blocked)
    scored = add_betweenness(nodes.copy(), edges)
    assert "betweenness" in scored.columns
    assert scored["betweenness"].isna().all()


def test_structural_summary_counts(net):
    _, _, edges, nodes = net
    s = structural_summary(nodes, edges)
    assert s["edges"] == 8
    assert s["edges_served_by_one_route"] == 8
    assert s["hub_stops_3plus_routes"] == 0  # X serves 2, not 3


def test_empty_network_does_not_crash():
    empty = pd.DataFrame(columns=["trip_id", "from_stop_id", "to_stop_id", "dist_mi",
                                  "mph", "route_short_name"])
    edges = build_edges(empty)
    assert edges.empty and list(edges.columns)[:2] == ["from_stop_id", "to_stop_id"]
