"""Tests for snapping stations to graph nodes and the unroutable-pair report."""

import json

import geopandas as gpd
import networkx as nx
import pandas as pd
import pytest

import bubi.routing.router as router_module
from bubi.routing.map_matching import CorridorMatcher, make_corridor_matcher
from bubi.routing.report import NO_PATH, STATION_TOO_FAR, STATION_UNKNOWN, unroutable_report
from bubi.routing.router import (
    build_graph,
    compute_edge_weight,
    interpolate_bridge_grade,
    route_station_pairs,
)
from bubi.routing.snapping import snap_stations

# the sample stations lie exactly on the nodes of the sample edges: futar_00k is node nk
FAR_STATION = {"station_id": "far_away", "name": "Far away", "lat": 47.54, "lon": 19.00}
# 0.0002 degrees (about 22 m) north of node n2, which is futar_002
NEAR_N2 = {"station_id": "near_n2", "name": "Near n2", "lat": 47.4895, "lon": 19.0617}


def _graph(edges) -> nx.MultiDiGraph:
    """Street graph from an edges table, using the u and v parts of each edge_id."""
    graph = nx.MultiDiGraph()
    for edge_id in edges["edge_id"]:
        u, v, key = edge_id.split("-")
        graph.add_edge(u, v, key=int(key))
    return graph


def _route_edges(*edge_ids: str) -> str:
    """The JSON array the routes table stores in the edges cell."""
    return json.dumps(list(edge_ids))


def _trips(*rows: tuple[str, str, float]) -> pd.DataFrame:
    """Trip matrix from ``(start, end, trip_count)`` rows."""
    return pd.DataFrame(
        [("baseline", start, end, count) for start, end, count in rows],
        columns=["scenario", "start_station_id", "end_station_id", "trip_count"],
    )


def _snapped(**node_of: str | None) -> pd.DataFrame:
    """Snapping result by hand: ``station_id=node`` pairs, ``None`` meaning too far."""
    return pd.DataFrame(
        {
            "station_id": list(node_of),
            "node_id": list(node_of.values()),
            "distance_m": 0.0,
            "too_far": [node is None for node in node_of.values()],
        }
    )


# --- snapping -------------------------------------------------------------------------------


def test_stations_snap_to_their_nearest_node(sample_stations, sample_edges):
    snapped = snap_stations(sample_stations, sample_edges)

    assert dict(zip(snapped["station_id"], snapped["node_id"])) == {
        "futar_001": "n1",
        "futar_002": "n2",
        "futar_003": "n3",
        "futar_004": "n4",
        "futar_005": "n5",
    }
    assert not snapped["too_far"].any()
    assert (snapped["distance_m"] < 1.0).all()


def test_distance_is_in_metres_and_threshold_decides_the_flag(sample_edges):
    stations = pd.DataFrame([NEAR_N2])

    within = snap_stations(stations, sample_edges, max_distance_m=30.0)
    beyond = snap_stations(stations, sample_edges, max_distance_m=10.0)

    assert within["node_id"].tolist() == ["n2"]
    assert 20.0 < within["distance_m"].iloc[0] < 25.0
    assert not within["too_far"].iloc[0]
    assert beyond["too_far"].iloc[0]


def test_station_too_far_from_the_graph_is_flagged_not_snapped(sample_stations, sample_edges):
    stations = pd.concat([sample_stations, pd.DataFrame([FAR_STATION])], ignore_index=True)

    snapped = snap_stations(stations, sample_edges).set_index("station_id")

    assert snapped.loc["far_away", "too_far"]
    assert pd.isna(snapped.loc["far_away", "node_id"])
    assert snapped.loc["far_away", "distance_m"] > 1000.0
    assert not snapped.drop(index="far_away")["too_far"].any()


# --- unroutable-pair report -----------------------------------------------------------------


def test_normal_pairs_are_all_routable(sample_stations, sample_edges, sample_trip_matrix):
    snapped = snap_stations(sample_stations, sample_edges)
    trips = sample_trip_matrix[sample_trip_matrix["scenario"] == "baseline"]

    report = unroutable_report(_graph(sample_edges), trips, snapped)

    assert report.total_pairs == len(trips)
    assert report.unroutable_pairs == 0
    assert report.dropped_trips == 0.0
    assert report.total_trips == trips["trip_count"].sum()
    assert report.pairs.empty


def test_pairs_with_a_station_too_far_from_the_graph_are_dropped(
    sample_stations, sample_edges, sample_trip_matrix
):
    stations = pd.concat([sample_stations, pd.DataFrame([FAR_STATION])], ignore_index=True)
    baseline = sample_trip_matrix[sample_trip_matrix["scenario"] == "baseline"]
    trips = pd.concat(
        [
            baseline,
            _trips(("far_away", "futar_001", 40.0), ("futar_002", "far_away", 7.0)),
        ],
        ignore_index=True,
    )
    snapped = snap_stations(stations, sample_edges)

    report = unroutable_report(_graph(sample_edges), trips, snapped)

    assert report.total_pairs == len(baseline) + 2
    assert report.unroutable_pairs == 2
    assert report.dropped_trips == 47.0
    assert report.pairs["reason"].tolist() == [STATION_TOO_FAR, STATION_TOO_FAR]


def test_disconnected_pair_is_unroutable():
    graph = nx.MultiDiGraph([("n1", "n2"), ("n2", "n1"), ("x1", "x2"), ("x2", "x1")])
    snapped = _snapped(a="n1", b="n2", island="x1")
    trips = _trips(("a", "b", 5.0), ("a", "island", 30.0), ("island", "a", 12.0))

    report = unroutable_report(graph, trips, snapped)

    assert report.total_pairs == 3
    assert report.unroutable_pairs == 2
    assert report.total_trips == 47.0
    assert report.dropped_trips == 42.0
    assert report.pairs["reason"].tolist() == [NO_PATH, NO_PATH]


def test_one_way_street_is_routable_in_one_direction_only():
    graph = nx.MultiDiGraph([("n1", "n2")])
    snapped = _snapped(a="n1", b="n2")

    report = unroutable_report(graph, _trips(("a", "b", 3.0), ("b", "a", 4.0)), snapped)

    assert report.unroutable_pairs == 1
    assert report.dropped_trips == 4.0
    assert report.pairs[["start_station_id", "end_station_id"]].values.tolist() == [["b", "a"]]


def test_station_missing_from_the_snapping_result_is_reported():
    graph = nx.MultiDiGraph([("n1", "n2")])

    report = unroutable_report(graph, _trips(("a", "ghost", 9.0)), _snapped(a="n1"))

    assert report.unroutable_pairs == 1
    assert report.dropped_trips == 9.0
    assert report.pairs["reason"].tolist() == [STATION_UNKNOWN]


def test_unroutable_report_reuses_routed_pairs():
    """Given the router's routed pairs, the report never walks the graph again."""
    graph = _weighted_graph()  # A -> B exists, B -> A does not
    snapped = pd.DataFrame(
        {
            "station_id": ["A", "B"],
            "node_id": ["A", "B"],
            "distance_m": [0.0, 0.0],
            "too_far": [False, False],
        }
    )
    trips = _trips(("A", "B", 4.0), ("B", "A", 6.0))

    def _fail(*_args, **_kwargs):
        raise AssertionError("descendants() must not run when routed pairs are given")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(router_module.nx, "descendants", _fail)
        report = unroutable_report(graph, trips, snapped, routed_pairs={("A", "B")})

    assert report.total_pairs == 2
    assert report.unroutable_pairs == 1
    assert report.dropped_trips == 6.0
    assert report.pairs["reason"].tolist() == [NO_PATH]


# --- route_station_pairs (issue #36) --------------------------------------------------------


def _weighted_graph() -> nx.MultiDiGraph:
    """Build a small directed graph with length_m and grade for routing tests.

    Graph:
        A ---> B (500m, grade=0.0)   flat
        B ---> A (500m, grade=0.0)   flat
        A ---> C (400m, grade=0.05)  uphill A->C
        C ---> A (400m, grade=-0.05) downhill C->A (negated grade)
        B ---> C (300m, grade=0.0)   flat

    With alpha=3.0:
        A->B weight = 500 * (1 + 0) = 500
        B->A weight = 500 * (1 + 0) = 500
        A->C weight = 400 * (1 + 3*0.05) = 400 * 1.15 = 460
        C->A weight = 400 * (1 + 0) = 400  (grade=-0.05, max(0, -0.05)=0)
        B->C weight = 300 * (1 + 0) = 300
    """
    g = nx.MultiDiGraph()
    g.add_edge("A", "B", key=0, length_m=500.0, grade=0.0)
    g.add_edge("B", "A", key=0, length_m=500.0, grade=0.0)
    g.add_edge("A", "C", key=0, length_m=400.0, grade=0.05)
    g.add_edge("C", "A", key=0, length_m=400.0, grade=-0.05)
    g.add_edge("B", "C", key=0, length_m=300.0, grade=0.0)
    return g


def _station_df(*ids: str) -> pd.DataFrame:
    """Station DataFrame where station_ids are the same as node_ids (identity snap)."""
    return pd.DataFrame({"station_id": list(ids)})


def test_connected_pair_is_routed():
    """A connected pair produces a route with the correct edges and trip_count."""
    graph = _weighted_graph()
    stations = _station_df("A", "B")
    trips = _trips(("A", "B", 10.0))

    df_routes, report = route_station_pairs(graph, trips, stations, alpha=3.0)

    assert len(df_routes) == 1
    assert report["routed_pairs"] == 1
    assert report["unroutable_pairs"] == 0
    assert report["dropped_trips"] == 0.0

    row = df_routes.iloc[0]
    assert row["start_station_id"] == "A"
    assert row["end_station_id"] == "B"
    assert row["route_type"] == "synthetic"
    assert row["trip_count"] == 10.0
    assert row["edges"] == _route_edges("A-B-0")


def test_unreachable_pair_is_reported():
    """An unreachable pair (disconnected island) is dropped and reported."""
    graph = _weighted_graph()
    # Add an isolated node
    graph.add_node("island")
    stations = _station_df("A", "island")
    trips = _trips(("A", "island", 25.0), ("island", "A", 15.0))

    df_routes, report = route_station_pairs(graph, trips, stations, alpha=3.0)

    assert len(df_routes) == 0
    assert report["routed_pairs"] == 0
    assert report["unroutable_pairs"] == 2
    assert report["dropped_trips"] == 40.0


def test_flat_versus_uphill_route_prefers_flat():
    """Dijkstra with slope penalty picks the flat path over the shorter uphill one.

    From A to C:
        - Direct: A->C = 400m * (1 + 3*0.05) = 460 (uphill)
        - Via B:  A->B + B->C = 500 + 300 = 800 (flat, but longer)

    Direct (460) < via-B (800), so the direct uphill route wins despite the penalty.
    But let's make a graph where the flat path actually wins.
    """
    g = nx.MultiDiGraph()
    # Direct path: short but steep uphill
    g.add_edge("A", "C", key=0, length_m=200.0, grade=0.3)  # 200*(1+3*0.3)=200*1.9=380
    # Flat detour: longer but no grade
    g.add_edge("A", "B", key=0, length_m=150.0, grade=0.0)  # 150*(1+0)=150
    g.add_edge("B", "C", key=0, length_m=150.0, grade=0.0)  # 150*(1+0)=150
    # Flat via-B total: 300; direct uphill: 380 => flat wins

    stations = _station_df("A", "B", "C")
    trips = _trips(("A", "C", 5.0))

    df_routes, _report = route_station_pairs(g, trips, stations, alpha=3.0)

    assert len(df_routes) == 1
    # Should pick the flat detour A->B->C over the direct uphill A->C
    assert df_routes.iloc[0]["edges"] == _route_edges("A-B-0", "B-C-0")


def test_reverse_direction_uses_negated_grade():
    """Downhill direction (negated grade) gets no penalty, producing a cheaper route.

    A->C uphill:   400*(1+3*0.05) = 460
    C->A downhill: 400*(1+0)      = 400  (grade=-0.05, clamped to 0)
    """
    graph = _weighted_graph()
    stations = _station_df("A", "C")
    trips = _trips(("A", "C", 7.0), ("C", "A", 3.0))

    df_routes, _report = route_station_pairs(graph, trips, stations, alpha=3.0)

    assert len(df_routes) == 2
    ac_route = df_routes[df_routes["start_station_id"] == "A"].iloc[0]
    ca_route = df_routes[df_routes["start_station_id"] == "C"].iloc[0]

    # Both take the direct edge (it's the only path with those directions)
    assert ac_route["edges"] == _route_edges("A-C-0")
    assert ca_route["edges"] == _route_edges("C-A-0")


def test_route_cache_avoids_recomputation():
    """Cache is populated on first call and reused on second call for the same node pair."""
    graph = _weighted_graph()
    stations = _station_df("A", "B")
    cache: dict[tuple[str, str], list[str]] = {}

    trips1 = _trips(("A", "B", 10.0))
    _df1, report1 = route_station_pairs(graph, trips1, stations, route_cache=cache)
    assert report1["pairs_computed"] == 1
    assert report1["pairs_cached"] == 0
    assert ("A", "B") in cache

    trips2 = _trips(("A", "B", 20.0))
    _df2, report2 = route_station_pairs(graph, trips2, stations, route_cache=cache)
    assert report2["pairs_computed"] == 0
    assert report2["pairs_cached"] == 1


def test_grouped_routing_matches_per_pair_on_a_tied_grid(monkeypatch):
    """One source search and one search per pair return the same edges, ties included."""
    side = 4
    graph = nx.MultiDiGraph()
    for row in range(side):
        for col in range(side):
            node = f"n{row}{col}"
            if col + 1 < side:
                east = f"n{row}{col + 1}"
                graph.add_edge(node, east, key=0, length_m=100.0, grade=0.0)
                graph.add_edge(east, node, key=0, length_m=100.0, grade=0.0)
            if row + 1 < side:
                south = f"n{row + 1}{col}"
                graph.add_edge(node, south, key=0, length_m=100.0, grade=0.0)
                graph.add_edge(south, node, key=0, length_m=100.0, grade=0.0)

    stations = _station_df(*[f"n{row}{col}" for row in range(side) for col in range(side)])
    trips = _trips(
        *[("n00", station, 1.0) for station in stations["station_id"] if station != "n00"]
    )

    monkeypatch.setattr(router_module, "MIN_GROUPED_TARGETS", 1)
    grouped, grouped_report = route_station_pairs(graph, trips, stations, alpha=3.0)

    monkeypatch.setattr(router_module, "MIN_GROUPED_TARGETS", 10_000)
    per_pair, per_pair_report = route_station_pairs(graph, trips, stations, alpha=3.0)

    pd.testing.assert_frame_equal(grouped, per_pair)
    assert grouped_report["pairs_computed"] == per_pair_report["pairs_computed"]
    assert grouped_report["pairs_cached"] == per_pair_report["pairs_cached"]


def test_worker_processes_match_serial_routing(monkeypatch):
    """Routing with several worker processes returns exactly the serial table."""
    side = 5
    graph = nx.MultiDiGraph()
    for row in range(side):
        for col in range(side):
            node = f"n{row}{col}"
            if col + 1 < side:
                east = f"n{row}{col + 1}"
                graph.add_edge(node, east, key=0, length_m=100.0, grade=0.0)
                graph.add_edge(east, node, key=0, length_m=100.0, grade=0.0)
            if row + 1 < side:
                south = f"n{row + 1}{col}"
                graph.add_edge(node, south, key=0, length_m=100.0, grade=0.0)
                graph.add_edge(south, node, key=0, length_m=100.0, grade=0.0)

    stations = _station_df(*[f"n{row}{col}" for row in range(side) for col in range(side)])
    trips = _trips(*[(f"n{row}{col}", "n00", 1.0) for row in range(side) for col in range(side)])

    monkeypatch.setattr(router_module, "MIN_GROUPED_TARGETS", 2)
    serial, serial_report = route_station_pairs(graph, trips, stations, alpha=3.0)
    parallel, parallel_report = route_station_pairs(graph, trips, stations, alpha=3.0, workers=2)

    assert len(parallel) > 0
    pd.testing.assert_frame_equal(serial, parallel)
    assert parallel_report["pairs_computed"] == serial_report["pairs_computed"]
    assert parallel_report["workers"] == 2


def test_progress_callback_reports_every_source():
    """The progress callback ends on (sources, sources), serial and parallel alike."""
    graph = _weighted_graph()
    stations = _station_df("A", "B", "C")
    trips = _trips(("A", "B", 1.0), ("B", "C", 1.0), ("C", "A", 1.0))

    calls: list[tuple[int, int]] = []
    route_station_pairs(
        graph, trips, stations, alpha=3.0, progress=lambda d, t: calls.append((d, t))
    )

    assert calls[-1] == (3, 3)
    assert [done for done, _total in calls] == [1, 2, 3]


def test_identical_routes_merged_by_summing_trip_count():
    """Two trip-matrix rows for the same pair in the same scenario are merged."""
    graph = _weighted_graph()
    stations = _station_df("A", "B")
    trips = pd.DataFrame(
        [
            ("baseline", "A", "B", 10.0),
            ("baseline", "A", "B", 5.0),
        ],
        columns=["scenario", "start_station_id", "end_station_id", "trip_count"],
    )

    df_routes, _report = route_station_pairs(graph, trips, stations, alpha=3.0)

    assert len(df_routes) == 1
    assert df_routes.iloc[0]["trip_count"] == 15.0


def test_output_validates_against_routes_schema():
    """Output DataFrame passes RoutesSchema validation with route_type='synthetic'."""
    from bubi.contracts.schemas import RoutesSchema

    graph = _weighted_graph()
    stations = _station_df("A", "B", "C")
    trips = _trips(("A", "B", 10.0), ("B", "C", 5.0))

    df_routes, _report = route_station_pairs(graph, trips, stations, alpha=3.0)

    # Should not raise
    RoutesSchema.validate(df_routes)
    assert (df_routes["route_type"] == "synthetic").all()


def test_same_station_pair_produces_empty_edge_list():
    """A trip from a station to itself produces a route with an empty edge list."""
    graph = _weighted_graph()
    stations = _station_df("A")
    trips = _trips(("A", "A", 2.0))

    df_routes, report = route_station_pairs(graph, trips, stations, alpha=3.0)

    assert len(df_routes) == 1
    assert df_routes.iloc[0]["edges"] == _route_edges()
    assert report["routed_pairs"] == 1


def test_route_station_pairs_with_edges_geodataframe(
    sample_stations, sample_edges, sample_trip_matrix
):
    """Full integration: build graph from edges GeoDataFrame, snap stations, route."""
    graph = build_graph(sample_edges, alpha=3.0)
    trips = sample_trip_matrix[sample_trip_matrix["scenario"] == "baseline"]

    df_routes, report = route_station_pairs(
        graph, trips, sample_stations, alpha=3.0, edges=sample_edges
    )

    assert report["unroutable_pairs"] == 0
    assert report["routed_pairs"] > 0
    assert len(df_routes) > 0
    assert (df_routes["route_type"] == "synthetic").all()
    assert (df_routes["trip_count"] > 0).all()


def test_build_graph_sets_correct_weights(sample_edges):
    """build_graph produces edges with the correct compute_edge_weight values."""
    graph = build_graph(sample_edges, alpha=3.0)

    for u, v, key, data in graph.edges(keys=True, data=True):
        expected = compute_edge_weight(
            data["length_m"],
            data["grade"],
            alpha=3.0,
            has_dedicated_lane=data["has_dedicated_lane"],
        )
        assert data["weight"] == expected, f"edge {u}-{v}-{key}"


def _parallel_lane_graph(
    car_length_m: float,
    lane_length_m: float,
    lane_grade: float = 0.0,
    no_lane_penalty: float = 0.05,
) -> nx.MultiDiGraph:
    edges = gpd.GeoDataFrame(
        {
            "edge_id": ["A-B-0", "A-B-1"],
            "length_m": [car_length_m, lane_length_m],
            "grade": [0.0, lane_grade],
            "has_dedicated_lane": [False, True],
        }
    )
    return build_graph(edges, no_lane_penalty=no_lane_penalty)


def _route_ab(graph: nx.MultiDiGraph) -> str:
    routes, _ = route_station_pairs(
        graph,
        _trips(("A", "B", 1.0)),
        _station_df("A", "B"),
    )
    return routes.iloc[0]["edges"]


@pytest.mark.parametrize(
    ("lane_length_m", "no_lane_penalty", "expected_edge"),
    [
        (301.4, 0.05, "A-B-1"),
        (310.0, 0.05, "A-B-0"),
        (301.4, 0.02, "A-B-0"),
    ],
)
def test_parallel_lane_preference_is_limited_by_the_configured_tolerance(
    lane_length_m: float, no_lane_penalty: float, expected_edge: str
):
    graph = _parallel_lane_graph(292.1, lane_length_m, no_lane_penalty=no_lane_penalty)

    assert _route_ab(graph) == _route_edges(expected_edge)


def test_steep_parallel_lane_does_not_override_the_uphill_penalty():
    graph = _parallel_lane_graph(292.1, 301.4, lane_grade=0.1)

    assert _route_ab(graph) == _route_edges("A-B-0")


def test_no_lane_penalty_preserves_shortest_path_when_all_routes_are_car_edges():
    edges = gpd.GeoDataFrame(
        {
            "edge_id": ["A-B-0", "A-C-0", "C-B-0"],
            "length_m": [201.0, 90.0, 100.0],
            "grade": [0.0, 0.0, 0.0],
            "has_dedicated_lane": [False, False, False],
        }
    )
    graph = build_graph(edges)
    baseline_graph = build_graph(edges, no_lane_penalty=0.0)

    assert _route_ab(graph) == _route_edges("A-C-0", "C-B-0")
    assert _route_ab(graph) == _route_ab(baseline_graph)


# --- robustness: disconnected graph (task.md criterion 1) -----------------------------------


def test_disconnected_graph_reports_every_unroutable_pair_no_crash():
    """A fully disconnected graph reports every pair as unroutable without crashing.

    Two separate components: {A, B} and {X, Y}. Trips across the boundary are
    dropped; trips within a component are routed.
    """
    g = nx.MultiDiGraph()
    g.add_edge("A", "B", key=0, length_m=100.0, grade=0.0)
    g.add_edge("B", "A", key=0, length_m=100.0, grade=0.0)
    g.add_edge("X", "Y", key=0, length_m=200.0, grade=0.0)
    g.add_edge("Y", "X", key=0, length_m=200.0, grade=0.0)

    stations = _station_df("A", "B", "X", "Y")
    trips = _trips(
        ("A", "B", 10.0),  # routable within component 1
        ("A", "X", 20.0),  # cross-component: unroutable
        ("X", "A", 15.0),  # cross-component: unroutable
        ("X", "Y", 5.0),  # routable within component 2
        ("B", "Y", 8.0),  # cross-component: unroutable
    )

    df_routes, report = route_station_pairs(g, trips, stations, alpha=3.0)

    assert report["unroutable_pairs"] == 3
    assert report["dropped_trips"] == 43.0
    assert report["routed_pairs"] == 2
    assert len(df_routes) == 2
    routed_pairs = set(zip(df_routes["start_station_id"], df_routes["end_station_id"]))
    assert routed_pairs == {("A", "B"), ("X", "Y")}


# --- robustness: bridge/tunnel interpolation (task.md criterion 2) --------------------------


def test_interpolate_bridge_grade_zeroes_false_slope():
    """A bridge tagged in OSM gets grade=0 instead of a false DEM-derived slope."""
    raw_grade = -0.15  # DEM says the bridge drops into a river valley
    assert interpolate_bridge_grade(raw_grade, is_bridge=True) == 0.0
    assert interpolate_bridge_grade(raw_grade, is_tunnel=True) == 0.0
    # A normal edge keeps its grade
    assert interpolate_bridge_grade(raw_grade) == raw_grade


def test_bridge_grade_changes_route_choice():
    """Without bridge interpolation the route avoids a false uphill; with it, the bridge wins.

    Graph:
        A --bridge--> B: 100m, raw DEM grade=0.2 (false: the bridge is flat)
        A --> M --> B:    200m, grade=0.0 (flat detour)

    Without interpolation:
        A->B direct = 100 * (1 + 3*0.2) = 160
        A->M->B     = 200 * (1 + 0) = 200
        Direct wins at 160 vs 200, but cost is inflated.

    With interpolation (bridge grade zeroed):
        A->B direct = 100 * (1 + 0) = 100
        A->M->B     = 200
        Direct still wins, and at the correct cost.
    """
    # With false grade: bridge has grade 0.2 (not interpolated)
    g_false = nx.MultiDiGraph()
    g_false.add_edge("A", "B", key=0, length_m=100.0, grade=0.2)
    g_false.add_edge("A", "M", key=0, length_m=100.0, grade=0.0)
    g_false.add_edge("M", "B", key=0, length_m=100.0, grade=0.0)

    # With interpolation: bridge grade zeroed
    g_interp = nx.MultiDiGraph()
    g_interp.add_edge("A", "B", key=0, length_m=100.0, grade=0.0)  # interpolated
    g_interp.add_edge("A", "M", key=0, length_m=100.0, grade=0.0)
    g_interp.add_edge("M", "B", key=0, length_m=100.0, grade=0.0)

    stations = _station_df("A", "B", "M")
    trips = _trips(("A", "B", 1.0))

    # Both choose direct, but the weight differs
    routes_false, _ = route_station_pairs(g_false, trips, stations, alpha=3.0)
    routes_interp, _ = route_station_pairs(g_interp, trips, stations, alpha=3.0)

    assert routes_false.iloc[0]["edges"] == _route_edges("A-B-0")
    assert routes_interp.iloc[0]["edges"] == _route_edges("A-B-0")

    # The false-grade version penalises the bridge; the interpolated one does not.
    # Verify via weight: false = 100*(1+0.6)=160, interpolated = 100*(1+0)=100
    w_false = g_false["A"]["B"][0].get("weight", compute_edge_weight(100.0, 0.2, 3.0))
    w_interp = g_interp["A"]["B"][0].get("weight", compute_edge_weight(100.0, 0.0, 3.0))
    assert w_false > w_interp


def test_bridge_that_would_divert_route_without_interpolation():
    """A steep false grade on a bridge forces a long detour; interpolation restores the short path.

    A --bridge--> B: 100m, raw DEM grade=0.5  => weight = 100*(1+1.5) = 250
    A --> M --> B:    120m total, grade=0.0    => weight = 120

    Without interpolation: detour wins (120 < 250).
    With interpolation:    bridge wins (100 < 120).
    """
    g_no_interp = nx.MultiDiGraph()
    g_no_interp.add_edge("A", "B", key=0, length_m=100.0, grade=0.5)
    g_no_interp.add_edge("A", "M", key=0, length_m=60.0, grade=0.0)
    g_no_interp.add_edge("M", "B", key=0, length_m=60.0, grade=0.0)

    g_interp = nx.MultiDiGraph()
    g_interp.add_edge("A", "B", key=0, length_m=100.0, grade=0.0)  # bridge: grade zeroed
    g_interp.add_edge("A", "M", key=0, length_m=60.0, grade=0.0)
    g_interp.add_edge("M", "B", key=0, length_m=60.0, grade=0.0)

    stations = _station_df("A", "B", "M")
    trips = _trips(("A", "B", 1.0))

    routes_no, _ = route_station_pairs(g_no_interp, trips, stations, alpha=3.0)
    routes_yes, _ = route_station_pairs(g_interp, trips, stations, alpha=3.0)

    # Without interpolation: takes the flat detour
    assert routes_no.iloc[0]["edges"] == _route_edges("A-M-0", "M-B-0")
    # With interpolation: takes the direct bridge
    assert routes_yes.iloc[0]["edges"] == _route_edges("A-B-0")


def test_build_graph_applies_bridge_interpolation():
    """build_graph zeroes grade for edges with is_bridge=True in the edges table."""
    import geopandas as gpd
    from shapely.geometry import LineString

    edges = gpd.GeoDataFrame(
        {
            "edge_id": ["n1-n2-0", "n2-n3-0"],
            "osm_way_id": [1, 2],
            "length_m": [100.0, 100.0],
            "has_dedicated_lane": [False, False],
            "grade": [-0.15, 0.05],
            "is_bridge": [True, False],
            "geometry": [
                LineString([(19.05, 47.50), (19.06, 47.50)]),
                LineString([(19.06, 47.50), (19.07, 47.50)]),
            ],
        },
        crs="EPSG:4326",
    )
    graph = build_graph(edges, alpha=3.0)

    # Bridge edge should have grade=0 (interpolated from -0.15)
    bridge_data = graph["n1"]["n2"][0]
    assert bridge_data["grade"] == 0.0
    assert bridge_data["weight"] == compute_edge_weight(100.0, 0.0, 3.0, has_dedicated_lane=False)

    # Normal edge keeps its grade
    normal_data = graph["n2"]["n3"][0]
    assert normal_data["grade"] == 0.05
    assert normal_data["weight"] == compute_edge_weight(100.0, 0.05, 3.0, has_dedicated_lane=False)


# --- robustness: parallel edges deterministic (task.md criterion 3) -------------------------


def test_parallel_edges_deterministic():
    """Two parallel edges between the same nodes: the lighter one is always chosen.

    A-->B has key=0 (length=300, grade=0, weight=300) and key=1 (length=100, grade=0,
    weight=100). key=1 should always be chosen.
    """
    g = nx.MultiDiGraph()
    g.add_edge("A", "B", key=0, length_m=300.0, grade=0.0)
    g.add_edge("A", "B", key=1, length_m=100.0, grade=0.0)

    stations = _station_df("A", "B")
    trips = _trips(("A", "B", 5.0))

    for _ in range(5):
        df, _ = route_station_pairs(g, trips, stations, alpha=3.0)
        assert df.iloc[0]["edges"] == _route_edges("A-B-1")


def test_parallel_edges_same_weight_deterministic():
    """Two parallel edges with equal weight: the one with lower key wins deterministically."""
    g = nx.MultiDiGraph()
    g.add_edge("A", "B", key=0, length_m=100.0, grade=0.0)
    g.add_edge("A", "B", key=1, length_m=100.0, grade=0.0)

    stations = _station_df("A", "B")
    trips = _trips(("A", "B", 5.0))

    results = set()
    for _ in range(5):
        df, _ = route_station_pairs(g, trips, stations, alpha=3.0)
        results.add(df.iloc[0]["edges"])

    # Should always pick the same edge (key=0, the lower key)
    assert len(results) == 1
    assert results == {_route_edges("A-B-0")}


def test_same_input_twice_gives_same_route():
    """Running the router twice with identical input gives identical output."""
    graph = _weighted_graph()
    stations = _station_df("A", "B", "C")
    trips = _trips(("A", "B", 10.0), ("A", "C", 5.0), ("B", "C", 3.0))

    df1, report1 = route_station_pairs(graph, trips, stations, alpha=3.0)
    df2, report2 = route_station_pairs(graph, trips, stations, alpha=3.0)

    pd.testing.assert_frame_equal(df1.reset_index(drop=True), df2.reset_index(drop=True))
    assert report1 == report2


# --- robustness: degenerate inputs (task.md criterion 4) ------------------------------------


def test_single_station_produces_self_route():
    """A single station with a self-trip produces an empty-edge route."""
    g = nx.MultiDiGraph()
    g.add_edge("A", "A", key=0, length_m=0.0, grade=0.0)
    stations = _station_df("A")
    trips = _trips(("A", "A", 1.0))

    df_routes, report = route_station_pairs(g, trips, stations, alpha=3.0)

    assert len(df_routes) == 1
    assert df_routes.iloc[0]["edges"] == _route_edges()
    assert report["routed_pairs"] == 1
    assert report["unroutable_pairs"] == 0


def test_single_station_no_self_trip():
    """A single station with no trip produces an empty routes table."""
    g = nx.MultiDiGraph()
    g.add_node("A")
    stations = _station_df("A")
    trips = pd.DataFrame(columns=["scenario", "start_station_id", "end_station_id", "trip_count"])

    df_routes, report = route_station_pairs(g, trips, stations, alpha=3.0)

    assert len(df_routes) == 0
    assert report["total_pairs"] == 0
    assert report["routed_pairs"] == 0


def test_zero_trip_matrix():
    """An empty trip matrix produces an empty routes table and zero in every report field."""
    graph = _weighted_graph()
    stations = _station_df("A", "B", "C")
    trips = pd.DataFrame(columns=["scenario", "start_station_id", "end_station_id", "trip_count"])

    df_routes, report = route_station_pairs(graph, trips, stations, alpha=3.0)

    assert len(df_routes) == 0
    assert report["total_pairs"] == 0
    assert report["routed_pairs"] == 0
    assert report["unroutable_pairs"] == 0
    assert report["dropped_trips"] == 0.0
    assert report["pairs_computed"] == 0
    assert report["pairs_cached"] == 0


def test_station_outside_the_graph():
    """A station not present in the graph is flagged and its trips are dropped."""
    g = nx.MultiDiGraph()
    g.add_edge("A", "B", key=0, length_m=100.0, grade=0.0)
    g.add_edge("B", "A", key=0, length_m=100.0, grade=0.0)

    stations = _station_df("A", "B", "ghost")
    trips = _trips(
        ("A", "B", 10.0),
        ("ghost", "A", 20.0),
        ("B", "ghost", 15.0),
    )

    df_routes, report = route_station_pairs(g, trips, stations, alpha=3.0)

    assert report["unroutable_pairs"] == 2
    assert report["dropped_trips"] == 35.0
    assert report["routed_pairs"] == 1
    assert len(df_routes) == 1
    assert df_routes.iloc[0]["start_station_id"] == "A"
    assert df_routes.iloc[0]["end_station_id"] == "B"


# --- map-matching seam: CorridorMatcher & make_corridor_matcher (task.md criterion 5 & PR #70 §5)


def test_make_corridor_matcher_initialization(sample_edges):
    """make_corridor_matcher creates a CorridorMatcher with correct attributes and defaults."""
    bbox = (18.92, 47.35, 19.33, 47.61)
    matcher = make_corridor_matcher(sample_edges, bbox)

    assert isinstance(matcher, CorridorMatcher)
    assert matcher.edges is sample_edges
    assert matcher.study_area_bbox == bbox
    assert matcher.buffer_m == 50.0
    assert matcher.max_gap_m == 250.0
    assert len(matcher.drops) == 0
    assert matcher.suspect == []


def test_corridor_matcher_custom_parameters(sample_edges):
    """Custom buffer_m and max_gap_m are passed to CorridorMatcher."""
    bbox = (18.92, 47.35, 19.33, 47.61)
    matcher = make_corridor_matcher(sample_edges, bbox, buffer_m=75.0, max_gap_m=300.0)

    assert matcher.buffer_m == 75.0
    assert matcher.max_gap_m == 300.0


def test_corridor_matcher_call_raises_not_implemented(sample_edges):
    """CorridorMatcher.__call__ documents that algorithm implementation follows in follow-up issue."""
    bbox = (18.92, 47.35, 19.33, 47.61)
    matcher = make_corridor_matcher(sample_edges, bbox)

    points = pd.DataFrame(
        {
            "trip_id": ["t01"],
            "timestamp": ["2026-10-18T10:00:00Z"],
            "lat": [47.4979],
            "lon": [19.0541],
            "timestamp_utc": [pd.Timestamp("2026-10-18 10:00:00", tz="UTC")],
        }
    )

    with pytest.raises(NotImplementedError, match="CorridorMatcher algorithm"):
        matcher(points)


def test_corridor_matcher_seam_wires_into_convert_observed_routes(sample_edges, sample_stations):
    """Seam check: a CorridorMatcher subclass stands in for CS 2's matcher with convert_observed_routes."""
    from bubi.contracts.schemas import RoutesSchema
    from bubi.ingestion.observed_routes import convert_observed_routes

    bbox = (18.92, 47.35, 19.33, 47.61)

    class MockCorridorMatcher(CorridorMatcher):
        def __call__(self, points: pd.DataFrame) -> list[str]:
            # Mock match returning a known edge for t01, unmatchable for others
            trip_id = points["trip_id"].iloc[0]
            if trip_id == "t01":
                return ["n1-n2-0"]
            self.drops["gap"] += 1
            return []

    matcher = MockCorridorMatcher(sample_edges, bbox)
    trips = pd.DataFrame(
        [
            ("t01", "futar_001", "futar_002", "2026-10-18T10:00:00Z", "2026-10-18T10:15:00Z"),
            ("t02", "futar_002", "futar_003", "2026-10-18T11:00:00Z", "2026-10-18T11:20:00Z"),
        ],
        columns=["trip_id", "start_station_id", "end_station_id", "start_time", "end_time"],
    )
    gps = pd.DataFrame(
        [
            ("t01", "2026-10-18T10:00:00Z", 47.4979, 19.0541),
            ("t01", "2026-10-18T10:15:00Z", 47.4893, 19.0617),
            ("t02", "2026-10-18T11:00:00Z", 47.4893, 19.0617),
            ("t02", "2026-10-18T11:20:00Z", 47.5058, 19.0632),
        ],
        columns=["trip_id", "timestamp", "lat", "lon"],
    )

    routes, report = convert_observed_routes(
        trips, gps, sample_stations, matcher=matcher, edges=sample_edges
    )

    RoutesSchema.validate(routes)
    assert len(routes) == 1
    assert routes.iloc[0]["edges"] == ["n1-n2-0"]
    assert routes.iloc[0]["route_type"] == "observed"
    assert report["converted_trips"] == 1
    assert report["unmatched_trace"] == 1
    assert matcher.drops["gap"] == 1


# --- missing grade edges (#67) ----------------------------------------------------------------


def test_build_graph_counts_nan_grades():
    """build_graph stores the number of NaN-grade edges in the graph attribute."""
    import geopandas as gpd
    from shapely.geometry import LineString

    edges = gpd.GeoDataFrame(
        {
            "edge_id": ["n1-n2-0", "n2-n3-0", "n3-n4-0"],
            "osm_way_id": [1, 2, 3],
            "length_m": [100.0, 100.0, 100.0],
            "has_dedicated_lane": [False, False, False],
            "grade": [float("nan"), 0.05, float("nan")],
            "geometry": [
                LineString([(19.05, 47.50), (19.06, 47.50)]),
                LineString([(19.06, 47.50), (19.07, 47.50)]),
                LineString([(19.07, 47.50), (19.08, 47.50)]),
            ],
        },
        crs="EPSG:4326",
    )
    graph = build_graph(edges, alpha=3.0)

    assert graph.graph.get("missing_grade_edges") == 2


def test_nan_grade_edges_appear_in_routing_report():
    """Edges with NaN grade are routed as flat; their count appears in the routing report."""
    import geopandas as gpd
    from shapely.geometry import LineString

    edges = gpd.GeoDataFrame(
        {
            "edge_id": ["n1-n2-0", "n2-n3-0", "n3-n4-0"],
            "osm_way_id": [1, 2, 3],
            "length_m": [100.0, 100.0, 100.0],
            "has_dedicated_lane": [False, False, False],
            "grade": [float("nan"), 0.05, float("nan")],
            "geometry": [
                LineString([(19.05, 47.50), (19.06, 47.50)]),
                LineString([(19.06, 47.50), (19.07, 47.50)]),
                LineString([(19.07, 47.50), (19.08, 47.50)]),
            ],
        },
        crs="EPSG:4326",
    )
    graph = build_graph(edges, alpha=3.0)
    stations = _station_df("n1", "n4")
    trips = _trips(("n1", "n4", 5.0))

    df_routes, report = route_station_pairs(graph, trips, stations, alpha=3.0)

    assert report["missing_grade_edges"] == 2
    assert len(df_routes) == 1  # still routes successfully


def test_zero_missing_grade_edges_when_all_grades_present():
    """No missing grade edges reported when all edges have valid grades."""
    graph = _weighted_graph()
    stations = _station_df("A", "B")
    trips = _trips(("A", "B", 1.0))

    _, report = route_station_pairs(graph, trips, stations, alpha=3.0)

    assert report["missing_grade_edges"] == 0


def test_nan_grade_via_ensure_weights_counted_in_report():
    """A manually constructed graph edge with NaN grade is counted via _ensure_weights."""
    g = nx.MultiDiGraph()
    g.add_edge("A", "B", key=0, length_m=100.0, grade=float("nan"))
    # No "weight" attr — _ensure_weights will add it and count the NaN grade
    stations = _station_df("A", "B")
    trips = _trips(("A", "B", 1.0))

    df, report = route_station_pairs(g, trips, stations, alpha=3.0)

    assert report["missing_grade_edges"] == 1
    assert df.iloc[0]["edges"] == _route_edges("A-B-0")


def test_nan_grade_logged_as_warning(caplog):
    """A warning is emitted when at least one edge has a missing grade."""
    import logging

    import geopandas as gpd
    from shapely.geometry import LineString

    edges = gpd.GeoDataFrame(
        {
            "edge_id": ["n1-n2-0"],
            "osm_way_id": [1],
            "length_m": [100.0],
            "has_dedicated_lane": [False],
            "grade": [float("nan")],
            "geometry": [LineString([(19.05, 47.50), (19.06, 47.50)])],
        },
        crs="EPSG:4326",
    )
    graph = build_graph(edges, alpha=3.0)
    stations = _station_df("n1", "n2")
    trips = _trips(("n1", "n2", 1.0))

    with caplog.at_level(logging.WARNING, logger="bubi.routing.router"):
        route_station_pairs(graph, trips, stations, alpha=3.0)

    assert any("had no grade" in msg for msg in caplog.messages)
