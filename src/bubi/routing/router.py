"""Slope-aware shortest path routing on OSMnx street graph."""

from __future__ import annotations

import itertools
import json
import logging
import math
import multiprocessing
from collections.abc import Callable
from typing import Any, Optional

import geopandas as gpd
import networkx as nx
import pandas as pd

from bubi.routing.report import unroutable_report
from bubi.routing.snapping import DEFAULT_MAX_SNAP_DISTANCE_M, snap_stations

logger = logging.getLogger(__name__)

# One full-source Dijkstra costs about 50 single-pair searches on the frozen graph
# (1.9 s versus 40 to 150 ms in the 2026-11-27 samples). Below this many targets
# per source, the single-pair search is cheaper.
MIN_GROUPED_TARGETS = 64
DEFAULT_NO_LANE_PENALTY = 0.05

# Worker processes receive the graph once through the pool initializer.
_WORKER_GRAPH: Optional[nx.MultiDiGraph] = None


def compute_edge_weight(
    length_m: float,
    grade: float,
    alpha: float = 3.0,
    has_dedicated_lane: bool = True,
    no_lane_penalty: float = DEFAULT_NO_LANE_PENALTY,
) -> float:
    """Compute slope- and lane-aware edge weight.

    Formula:
        cost = length_m * (1 + alpha * max(0, grade)) * lane_factor

    where ``lane_factor`` is ``1.0`` when ``has_dedicated_lane`` is ``True``
    and ``1.0 + no_lane_penalty`` otherwise. A uniform multiplier on edges
    without a dedicated lane cancels out between routes that share no lanes.
    """
    if no_lane_penalty < 0:
        raise ValueError(f"no_lane_penalty must be non-negative, got {no_lane_penalty!r}")
    uphill_penalty = alpha * max(0.0, grade)
    lane_factor = 1.0 if has_dedicated_lane else 1.0 + no_lane_penalty
    return length_m * (1.0 + uphill_penalty) * lane_factor


def interpolate_bridge_grade(
    grade: float,
    is_bridge: bool = False,
    is_tunnel: bool = False,
) -> float:
    """Replace false DEM grades on bridges and tunnels with zero.

    A DEM (Digital Elevation Model) samples ground or water-surface elevation,
    not the road surface.  A bridge over a river valley gets a large negative grade
    from the DEM even though the road is flat; a tunnel under a hill gets a large
    positive grade.  This function zeroes out the grade for edges tagged as bridge
    or tunnel in OSM, so ``compute_edge_weight`` does not penalise them.
    """
    if is_bridge or is_tunnel:
        return 0.0
    return grade


def build_graph(
    edges: gpd.GeoDataFrame,
    alpha: float = 3.0,
    no_lane_penalty: float = DEFAULT_NO_LANE_PENALTY,
) -> nx.MultiDiGraph:
    """Build a weighted directed graph from the edges table.

    Each edge gets ``length_m``, ``grade``, ``has_dedicated_lane``, and ``weight``
    (from :func:`compute_edge_weight`) as attributes.  The reverse direction of an
    edge uses the negated grade: travelling downhill costs less, travelling uphill
    costs more.

    If the edges table contains ``is_bridge`` or ``is_tunnel`` columns, grade is
    interpolated to zero for those edges before computing the weight.

    Edges whose grade is NaN are treated as flat (grade=0) and counted in the
    ``missing_grade_edges`` graph attribute so callers can surface the information.
    """
    if no_lane_penalty < 0:
        raise ValueError(f"no_lane_penalty must be non-negative, got {no_lane_penalty!r}")
    graph = nx.MultiDiGraph()
    has_grade = "grade" in edges.columns
    has_bridge = "is_bridge" in edges.columns
    has_tunnel = "is_tunnel" in edges.columns
    has_lane_col = "has_dedicated_lane" in edges.columns

    grades = edges["grade"] if has_grade else itertools.repeat(0.0)
    bridges = edges["is_bridge"] if has_bridge else itertools.repeat(False)
    tunnels = edges["is_tunnel"] if has_tunnel else itertools.repeat(False)
    lanes = edges["has_dedicated_lane"] if has_lane_col else itertools.repeat(False)

    missing_grade_count = 0
    for edge_id_raw, length_raw, grade_raw, bridge_raw, tunnel_raw, lane_raw in zip(
        edges["edge_id"], edges["length_m"], grades, bridges, tunnels, lanes
    ):
        edge_id = str(edge_id_raw)
        parts = edge_id.split("-")
        if len(parts) != 3:
            raise ValueError(f"edge_id must look like 'u-v-key', got {edge_id!r}")
        u, v = parts[0], parts[1]
        key = int(parts[2])
        length_m = float(length_raw)
        if has_grade:
            raw_grade = float(grade_raw) if pd.notna(grade_raw) else float("nan")
            if math.isnan(raw_grade):
                # Grade is absent for this edge; treat as flat and record the gap.
                missing_grade_count += 1
                raw_grade = 0.0
        else:
            raw_grade = 0.0
        is_bridge = bool(bridge_raw) if has_bridge and pd.notna(bridge_raw) else False
        is_tunnel = bool(tunnel_raw) if has_tunnel and pd.notna(tunnel_raw) else False
        has_dedicated_lane = bool(lane_raw) if has_lane_col and pd.notna(lane_raw) else False
        grade = interpolate_bridge_grade(raw_grade, is_bridge, is_tunnel)
        weight = compute_edge_weight(
            length_m,
            grade,
            alpha,
            has_dedicated_lane=has_dedicated_lane,
            no_lane_penalty=no_lane_penalty,
        )
        graph.add_edge(
            u,
            v,
            key=key,
            length_m=length_m,
            grade=grade,
            has_dedicated_lane=has_dedicated_lane,
            weight=weight,
        )
    graph.graph["missing_grade_edges"] = missing_grade_count
    return graph


def _edge_ids_for_path(graph: nx.MultiDiGraph, node_path: list[str]) -> list[str]:
    """Ordered edge_ids for a node path.

    When parallel edges connect two nodes, the lightest one is chosen. Ties are broken
    by key (lowest first) so the result is deterministic.
    """
    edge_ids: list[str] = []
    for a, b in zip(node_path[:-1], node_path[1:]):
        best_key: int | None = None
        best_weight = float("inf")
        for key in sorted(graph[a][b]):
            w = graph[a][b][key].get("weight", float("inf"))
            if w < best_weight:
                best_weight = w
                best_key = key
        edge_ids.append(f"{a}-{b}-{best_key}")
    return edge_ids


def _path_from_predecessors(
    predecessors: dict[str, list[str]],
    source_node: str,
    target_node: str,
) -> list[str] | None:
    """Rebuild one shortest path from a Dijkstra predecessor tree."""
    if source_node == target_node:
        return [source_node]
    if target_node not in predecessors:
        return None

    path = [target_node]
    node = target_node
    while node != source_node:
        parents = predecessors.get(node)
        if not parents:
            return None
        node = parents[0]
        path.append(node)
    path.reverse()
    return path


def _shortest_path_edges(
    graph: nx.MultiDiGraph,
    source_node: str,
    target_node: str,
) -> list[str] | None:
    """Return the ordered list of edge_ids on the shortest weighted path, or None if unreachable."""
    if source_node == target_node:
        return []
    try:
        node_path: list[str] = nx.shortest_path(graph, source_node, target_node, weight="weight")
    except nx.NetworkXNoPath:
        return None
    return _edge_ids_for_path(graph, node_path)


def _routes_from_source(
    graph: nx.MultiDiGraph,
    source: str,
    targets: list[str],
) -> dict[tuple[str, str], list[str]]:
    """Route every target of one source, grouped when the group is large enough."""
    routes: dict[tuple[str, str], list[str]] = {}
    if len(targets) < MIN_GROUPED_TARGETS:
        for target in targets:
            edge_list = _shortest_path_edges(graph, source, target)
            if edge_list is not None:
                routes[(source, target)] = edge_list
        return routes

    predecessors, _distances = nx.dijkstra_predecessor_and_distance(graph, source, weight="weight")
    for target in targets:
        node_path = _path_from_predecessors(predecessors, source, target)
        if node_path is not None:
            routes[(source, target)] = _edge_ids_for_path(graph, node_path)
    return routes


def _init_worker(graph: nx.MultiDiGraph) -> None:
    """Hand the graph to a pool worker once, instead of pickling it per task."""
    global _WORKER_GRAPH
    _WORKER_GRAPH = graph


def _pool_context() -> multiprocessing.context.BaseContext:
    """Prefer ``fork``: children then share the parent's graph instead of unpickling a copy.

    Six workers each unpickling the 75 MB freeze cost minutes of swap on a 16 GB
    laptop. Platforms without ``fork`` fall back to the default start method and
    receive the graph through :func:`_init_worker`.
    """
    try:
        return multiprocessing.get_context("fork")
    except ValueError:
        return multiprocessing.get_context()


def _worker_routes_from_source(task: tuple[str, list[str]]) -> dict[tuple[str, str], list[str]]:
    """Pool entry point; the graph arrives from :func:`_init_worker` or the fork."""
    source, targets = task
    return _routes_from_source(_WORKER_GRAPH, source, targets)


def _route_pending(
    graph: nx.MultiDiGraph,
    pending: dict[str, set[str]],
    *,
    workers: int = 1,
    progress: Callable[[int, int], None] | None = None,
) -> dict[tuple[str, str], list[str]]:
    """Route the pending sources, in worker processes when ``workers > 1``.

    Work is split by source, not by pair, so every task pays one Dijkstra for all of
    its destinations.  Process start costs are amortised by the multi-second turns;
    threads do not help because NetworkX runs in pure Python.
    """
    tasks = [(source, sorted(targets)) for source, targets in pending.items()]
    routes: dict[tuple[str, str], list[str]] = {}
    if not tasks:
        return routes
    if workers <= 1 or len(tasks) == 1:
        for done, task in enumerate(tasks, start=1):
            routes.update(_routes_from_source(graph, *task))
            if progress is not None:
                progress(done, len(tasks))
        return routes

    context = _pool_context()
    forked = context.get_start_method() == "fork"
    # Forked children inherit this assignment; the initializer covers spawn and forkserver.
    global _WORKER_GRAPH
    _WORKER_GRAPH = graph
    with context.Pool(
        processes=min(workers, len(tasks)),
        initializer=None if forked else _init_worker,
        initargs=() if forked else (graph,),
    ) as pool:
        for done, task_routes in enumerate(
            pool.imap_unordered(_worker_routes_from_source, tasks, chunksize=1), start=1
        ):
            routes.update(task_routes)
            if progress is not None:
                progress(done, len(tasks))
    return routes


def route_station_pairs(
    graph: nx.MultiDiGraph,
    df_trips: pd.DataFrame,
    df_stations: pd.DataFrame,
    alpha: float = 3.0,
    route_cache: Optional[dict[tuple[str, str], list[str]]] = None,
    edges: Optional[gpd.GeoDataFrame] = None,
    max_snap_distance_m: float = DEFAULT_MAX_SNAP_DISTANCE_M,
    no_lane_penalty: float = DEFAULT_NO_LANE_PENALTY,
    workers: int = 1,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Compute slope- and lane-aware shortest paths for trip pairs and aggregate volume.

    Pairs are grouped by source node. A source with at least ``MIN_GROUPED_TARGETS``
    destinations gets one Dijkstra for all of them; smaller groups keep the
    per-pair search, which is cheaper.

    Args:
        graph: NetworkX graph with length_m, grade, has_dedicated_lane, and weight edge attrs.
            Use :func:`build_graph` to create one from an edges GeoDataFrame.
        df_trips: Handoff trip matrix (TripMatrixSchema).
        df_stations: Station coordinates for snapping to graph nodes.
        alpha: Uphill slope penalty factor (only used if graph lacks ``weight`` attrs).
        route_cache: Shared dictionary caching shortest paths across scenarios.
            Keyed by ``(source_node, target_node)``.
        edges: Edges GeoDataFrame for spatial snapping.  When ``None``, snapping
            is skipped and station_ids are assumed to already be node_ids.
        max_snap_distance_m: Stations farther than this from every graph node are
            left unroutable. Raise it for sparse fixture graphs, where a station can
            sit more than the default 200 m from a node.
        no_lane_penalty: Relative weight penalty added to edges without a dedicated
            bike lane (only used if graph lacks ``weight`` attrs). Default ``0.05``.
        workers: Number of worker processes routing sources in parallel. ``1`` keeps
            everything in this process; raise it to use more CPU cores.
        progress: Called as ``progress(sources_done, sources_total)`` after each
            source finishes, for callers that print a progress line.

    Returns:
        Tuple of (pd.DataFrame adhering to RoutesSchema, routing_report_dict).
    """
    if route_cache is None:
        route_cache = {}

    # Ensure graph edges have weights; add them if missing
    _ensure_weights(graph, alpha, no_lane_penalty)

    # --- snapping -----------------------------------------------------------------
    if edges is not None:
        snapped = snap_stations(df_stations, edges, max_distance_m=max_snap_distance_m)
    else:
        # Without an edges GeoDataFrame we cannot snap spatially; assume station_ids
        # map directly to graph node_ids (useful for tests with synthetic graphs).
        snapped = _identity_snap(df_stations, graph)

    node_of: dict[str, str] = dict(
        zip(
            snapped.loc[~snapped["too_far"], "station_id"],
            snapped.loc[~snapped["too_far"], "node_id"],
        )
    )

    # --- routing ------------------------------------------------------------------
    route_rows: list[dict[str, Any]] = []
    initial_cache = set(route_cache)

    # One Dijkstra from a source reaches every destination, so batch the pairs by
    # origin. Sources with few targets keep the cheaper single-pair search.
    pending: dict[str, set[str]] = {}
    for _, row in df_trips.iterrows():
        src = node_of.get(str(row["start_station_id"]))
        dst = node_of.get(str(row["end_station_id"]))
        if src is None or dst is None or (src, dst) in route_cache:
            continue
        pending.setdefault(src, set()).add(dst)

    new_routes = _route_pending(graph, pending, workers=workers, progress=progress)
    route_cache.update(new_routes)

    # --- unroutable report --------------------------------------------------------
    # Anything the router could not reach is unroutable, so reuse its reachability
    # instead of walking the graph once more per source.
    report = unroutable_report(graph, df_trips, snapped, routed_pairs=set(route_cache))

    pairs_computed = len(new_routes)
    pairs_cached = 0
    emitted: set[tuple[str, str]] = set()
    for _, row in df_trips.iterrows():
        start_sid = str(row["start_station_id"])
        end_sid = str(row["end_station_id"])
        cache_key = (node_of.get(start_sid), node_of.get(end_sid))
        if cache_key[0] is None or cache_key[1] is None:
            continue
        if cache_key not in route_cache:
            continue

        edge_list = route_cache[cache_key]
        if cache_key in initial_cache or cache_key in emitted:
            pairs_cached += 1
        emitted.add(cache_key)

        route_rows.append(
            {
                "scenario": str(row["scenario"]),
                "start_station_id": start_sid,
                "end_station_id": end_sid,
                "route_type": "synthetic",
                "edges": json.dumps(edge_list),
                "trip_count": float(row["trip_count"]),
            }
        )

    # --- merge identical routes by summing trip_count -----------------------------
    if route_rows:
        df_routes = pd.DataFrame(route_rows)
        group_cols = ["scenario", "start_station_id", "end_station_id", "route_type", "edges"]
        df_routes = (
            df_routes.groupby(group_cols, as_index=False, sort=False)["trip_count"]
            .sum()
            .reset_index(drop=True)
        )
    else:
        df_routes = _empty_routes()

    # --- build report dict --------------------------------------------------------
    missing_grade_edges = graph.graph.get("missing_grade_edges", 0)
    routing_report = {
        "total_pairs": report.total_pairs,
        "routed_pairs": len(df_routes),
        "unroutable_pairs": report.unroutable_pairs,
        "total_trips": report.total_trips,
        "dropped_trips": report.dropped_trips,
        "pairs_computed": pairs_computed,
        "pairs_cached": pairs_cached,
        "missing_grade_edges": missing_grade_edges,
        "workers": workers,
    }

    logger.info(
        "Routing complete: %d pairs routed (%d computed, %d cached), "
        "%d unroutable pairs, %.0f dropped trips",
        routing_report["routed_pairs"],
        pairs_computed,
        pairs_cached,
        report.unroutable_pairs,
        report.dropped_trips,
    )
    if report.unroutable_pairs > 0:
        logger.warning(
            "%d unroutable pairs (%.0f trips dropped):\n%s",
            report.unroutable_pairs,
            report.dropped_trips,
            report.pairs.to_string(index=False),
        )
    if missing_grade_edges > 0:
        logger.warning(
            "%d graph edge(s) had no grade and were routed as flat.",
            missing_grade_edges,
        )

    return df_routes, routing_report


def _empty_routes() -> pd.DataFrame:
    """Return an empty DataFrame with the RoutesSchema columns."""
    return pd.DataFrame(
        columns=[
            "scenario",
            "start_station_id",
            "end_station_id",
            "route_type",
            "edges",
            "trip_count",
        ]
    )


def _ensure_weights(
    graph: nx.MultiDiGraph,
    alpha: float,
    no_lane_penalty: float = DEFAULT_NO_LANE_PENALTY,
) -> None:
    """Add ``weight`` attribute to edges that lack one.

    Edges with a NaN grade are treated as flat (grade=0) and counted in the
    ``missing_grade_edges`` graph attribute, accumulating on top of any count
    already set by :func:`build_graph`.
    """
    if no_lane_penalty < 0:
        raise ValueError(f"no_lane_penalty must be non-negative, got {no_lane_penalty!r}")
    missing = 0
    for _u, _v, data in graph.edges(data=True):
        if "weight" not in data:
            length_m = float(data.get("length_m", 0.0))
            raw_grade = float(data.get("grade", 0.0))
            if math.isnan(raw_grade):
                missing += 1
                raw_grade = 0.0
            has_lane = bool(data.get("has_dedicated_lane", False))
            data["weight"] = compute_edge_weight(
                length_m,
                raw_grade,
                alpha,
                has_dedicated_lane=has_lane,
                no_lane_penalty=no_lane_penalty,
            )
    # Accumulate into graph attribute (may already be set by build_graph)
    graph.graph["missing_grade_edges"] = graph.graph.get("missing_grade_edges", 0) + missing


def _identity_snap(
    df_stations: pd.DataFrame,
    graph: nx.MultiDiGraph,
) -> pd.DataFrame:
    """Build a snapping result by mapping each station_id directly to a graph node_id.

    Used when no edges GeoDataFrame is available.  A station whose id is not a node in
    the graph is flagged ``too_far``.
    """
    all_nodes = set(graph.nodes())
    rows: list[dict[str, Any]] = []
    for _, station in df_stations.iterrows():
        sid = str(station["station_id"])
        in_graph = sid in all_nodes
        rows.append(
            {
                "station_id": sid,
                "node_id": sid if in_graph else None,
                "distance_m": 0.0 if in_graph else float("inf"),
                "too_far": not in_graph,
            }
        )
    return pd.DataFrame(rows)
