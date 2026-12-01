"""Measure routing time and route-cache costs."""

from __future__ import annotations

import os
import statistics
import sys
import time
from dataclasses import dataclass
from typing import Any

import geopandas as gpd
import networkx as nx
import pandas as pd

from bubi.routing.router import route_station_pairs


@dataclass(frozen=True)
class RouteCacheMeasurement:
    """Timing and cache statistics for cold and warm routing passes."""

    requested_pairs: int
    routed_pairs: int
    unroutable_pairs: int
    source_nodes: int
    routed_pairs_per_source: float | None
    cold_seconds: float
    cold_seconds_per_pair: float | None
    cold_pairs_computed: int
    cold_pairs_cached: int
    cold_cache_hit_rate: float
    warm_seconds: float
    warm_seconds_per_pair: float | None
    warm_pairs_computed: int
    warm_pairs_cached: int
    warm_cache_hit_rate: float
    cache_entries: int
    cache_size_bytes: int
    missing_grade_edges: int
    workers: int


def default_workers() -> int:
    """One worker per CPU core this process may use, the same default as ``make routes``."""
    counter = getattr(os, "process_cpu_count", os.cpu_count)
    return max(1, counter() or 1)


def estimate_directed_pair_count(station_count: int) -> int:
    """Return the number of ordered, non-self station pairs."""
    if station_count < 0:
        raise ValueError("station_count must not be negative")
    return station_count * max(0, station_count - 1)


def route_cache_size_bytes(cache: dict[tuple[str, str], list[str]]) -> int:
    """Estimate the retained Python size of a route cache, including keys and paths."""
    seen: set[int] = set()

    def deep_size(value: Any) -> int:
        value_id = id(value)
        if value_id in seen:
            return 0
        seen.add(value_id)

        size = sys.getsizeof(value)
        if isinstance(value, dict):
            size += sum(deep_size(key) + deep_size(item) for key, item in value.items())
        elif isinstance(value, (list, tuple, set, frozenset)):
            size += sum(deep_size(item) for item in value)
        return size

    return deep_size(cache)


def measure_route_cache(
    graph: nx.MultiDiGraph,
    trips: pd.DataFrame,
    stations: pd.DataFrame,
    edges: gpd.GeoDataFrame,
    repeats: int = 3,
    workers: int = 1,
) -> RouteCacheMeasurement:
    """Measure median cold and warm routing passes over the same trip matrix.

    ``workers`` is passed to the router, so ``workers > 1`` times the parallel build.
    """
    if repeats < 1:
        raise ValueError("repeats must be at least 1")

    cold_times: list[float] = []
    cold_report: dict[str, Any] = {}
    retained_cache: dict[tuple[str, str], list[str]] = {}
    for run in range(repeats):
        run_cache: dict[tuple[str, str], list[str]] = {}
        started = time.perf_counter()
        _, report = route_station_pairs(
            graph, trips, stations, edges=edges, route_cache=run_cache, workers=workers
        )
        cold_times.append(time.perf_counter() - started)
        cold_report = report
        if run == 0:
            retained_cache = run_cache

    warm_times: list[float] = []
    warm_report: dict[str, Any] = {}
    for _ in range(repeats):
        started = time.perf_counter()
        _, report = route_station_pairs(
            graph, trips, stations, edges=edges, route_cache=retained_cache, workers=workers
        )
        warm_times.append(time.perf_counter() - started)
        warm_report = report

    cold_seconds = statistics.median(cold_times)
    warm_seconds = statistics.median(warm_times)
    cold_pairs = cold_report["pairs_computed"] + cold_report["pairs_cached"]
    warm_pairs = warm_report["pairs_computed"] + warm_report["pairs_cached"]

    sources = int(trips["start_station_id"].nunique())
    return RouteCacheMeasurement(
        requested_pairs=len(trips),
        routed_pairs=cold_pairs,
        unroutable_pairs=int(cold_report["unroutable_pairs"]),
        source_nodes=sources,
        routed_pairs_per_source=cold_pairs / sources if sources else None,
        cold_seconds=cold_seconds,
        cold_seconds_per_pair=cold_seconds / cold_pairs if cold_pairs else None,
        cold_pairs_computed=int(cold_report["pairs_computed"]),
        cold_pairs_cached=int(cold_report["pairs_cached"]),
        cold_cache_hit_rate=_cache_hit_rate(cold_report),
        warm_seconds=warm_seconds,
        warm_seconds_per_pair=warm_seconds / warm_pairs if warm_pairs else None,
        warm_pairs_computed=int(warm_report["pairs_computed"]),
        warm_pairs_cached=int(warm_report["pairs_cached"]),
        warm_cache_hit_rate=_cache_hit_rate(warm_report),
        cache_entries=len(retained_cache),
        cache_size_bytes=route_cache_size_bytes(retained_cache),
        missing_grade_edges=int(cold_report["missing_grade_edges"]),
        workers=workers,
    )


def _cache_hit_rate(report: dict[str, Any]) -> float:
    routed_pairs = report["pairs_computed"] + report["pairs_cached"]
    return report["pairs_cached"] / routed_pairs if routed_pairs else 0.0
