"""Measure routing performance and estimate Budapest-scale runtime.

Usage:
    make measure-routing
    make measure-routing ROUTING_ARGS="--repeats 5"
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import geopandas as gpd
import pandas as pd

from bubi.contracts.io import load_contract_table
from bubi.routing.performance import (
    RouteCacheMeasurement,
    default_workers,
    estimate_directed_pair_count,
    measure_route_cache,
)
from bubi.routing.router import build_graph

ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = ROOT / "tests" / "fixtures"
DEFAULT_CITY_STATIONS = 704


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return number


def _load_city_pair_count(station_count: int) -> tuple[int, str]:
    trips_path = ROOT / "data" / "processed" / "trip_matrix.parquet"
    if trips_path.exists():
        trips = load_contract_table("trip_matrix", trips_path)
        if not isinstance(trips, pd.DataFrame):
            raise TypeError(f"Expected a DataFrame for {trips_path}")
        baseline = trips.loc[trips["scenario"] == "baseline"]
        pair_count = baseline[["start_station_id", "end_station_id"]].drop_duplicates()
        return len(pair_count), f"distinct baseline pairs in {trips_path.relative_to(ROOT)}"
    return (
        estimate_directed_pair_count(station_count),
        "all ordered, non-self station pairs (upper-bound estimate)",
    )


def _load_city_station_count() -> int:
    stations_path = ROOT / "data" / "processed" / "stations.parquet"
    if not stations_path.exists():
        return DEFAULT_CITY_STATIONS
    stations = load_contract_table("stations", stations_path)
    if not isinstance(stations, pd.DataFrame):
        raise TypeError(f"Expected a DataFrame for {stations_path}")
    return len(stations)


def _seconds_per_pair(seconds: float | None) -> str:
    return "n/a" if seconds is None else f"{seconds * 1000:.3f} ms"


def _print_measurement(
    measurement: RouteCacheMeasurement,
    repeats: int,
    grade_column_present: bool,
) -> None:
    print(f"Measured routed pairs: {measurement.routed_pairs:,} of {measurement.requested_pairs:,}")
    print(f"Unroutable pairs: {measurement.unroutable_pairs:,}")
    print(
        f"Cold pass ({repeats} runs, median): {measurement.cold_seconds:.6f} s; "
        f"{_seconds_per_pair(measurement.cold_seconds_per_pair)} per routed pair; "
        f"{measurement.cold_pairs_computed:,} computed, "
        f"{measurement.cold_pairs_cached:,} cached "
        f"({measurement.cold_cache_hit_rate:.1%} hit rate)"
    )
    print(
        f"Warm pass ({repeats} runs, median): {measurement.warm_seconds:.6f} s; "
        f"{_seconds_per_pair(measurement.warm_seconds_per_pair)} per routed pair; "
        f"{measurement.warm_pairs_computed:,} computed, "
        f"{measurement.warm_pairs_cached:,} cached "
        f"({measurement.warm_cache_hit_rate:.1%} hit rate)"
    )
    if measurement.source_nodes:
        seconds_per_source = measurement.cold_seconds / measurement.source_nodes
        print(
            f"Source nodes: {measurement.source_nodes:,}; "
            f"{measurement.routed_pairs_per_source:.1f} routed pairs per source; "
            f"{seconds_per_source:.6f} s per source on a cold pass"
        )
    print(f"Routes avoided on warm replay: {measurement.warm_pairs_cached:,}")
    print(
        f"Cache retained: {measurement.cache_entries:,} routes, "
        f"approximately {measurement.cache_size_bytes:,} bytes"
    )
    print(f"Input grade column present: {'yes' if grade_column_present else 'no'}")
    print(
        f"Missing-grade edges treated as flat: {measurement.missing_grade_edges:,} "
        "(NaN grades only)"
    )
    if measurement.warm_seconds < measurement.cold_seconds:
        saved = measurement.cold_seconds - measurement.warm_seconds
        print(f"Cache pays off on a full replay; median replay saves {saved:.6f} s.")
    else:
        print(
            "Cache does not pay off for this workload: the warm replay was not "
            "faster than the cold pass."
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--edges",
        type=Path,
        default=FIXTURES_DIR / "sample_edges.parquet",
        help="Edges GeoParquet to benchmark (default: sample fixture).",
    )
    parser.add_argument(
        "--stations",
        type=Path,
        default=FIXTURES_DIR / "sample_stations.parquet",
        help="Stations table (default: sample fixture).",
    )
    parser.add_argument(
        "--trips",
        type=Path,
        default=FIXTURES_DIR / "sample_trip_matrix.parquet",
        help="Trip matrix (default: sample fixture).",
    )
    parser.add_argument(
        "--repeats",
        type=_positive_int,
        default=3,
        help="Number of timed cold and warm passes (default: 3).",
    )
    parser.add_argument(
        "--workers",
        type=_non_negative_int,
        default=0,
        help="Worker processes for routing (0 = one per CPU core, 1 = serial).",
    )
    args = parser.parse_args(argv)
    workers = args.workers or default_workers()

    edges = load_contract_table("edges", args.edges)
    if not isinstance(edges, gpd.GeoDataFrame):
        raise TypeError(f"Expected a GeoDataFrame for {args.edges}")
    stations = load_contract_table("stations", args.stations)
    if not isinstance(stations, pd.DataFrame):
        raise TypeError(f"Expected a DataFrame for {args.stations}")
    trips = load_contract_table("trip_matrix", args.trips)
    if not isinstance(trips, pd.DataFrame):
        raise TypeError(f"Expected a DataFrame for {args.trips}")

    baseline_trips = trips.loc[trips["scenario"] == "baseline"]
    if baseline_trips.empty:
        raise ValueError(f"No baseline trips found in {args.trips}")

    started = time.perf_counter()
    graph = build_graph(edges)
    graph_build_seconds = time.perf_counter() - started
    measurement = measure_route_cache(
        graph, baseline_trips, stations, edges, repeats=args.repeats, workers=workers
    )

    projected_stations = _load_city_station_count()
    projected_pairs, pair_source = _load_city_pair_count(projected_stations)

    print(
        f"Input graph: {graph.number_of_nodes():,} nodes, "
        f"{graph.number_of_edges():,} directed edges; "
        f"graph build: {graph_build_seconds:.6f} s"
    )
    print(f"Measured scenario: baseline; timed runs: {args.repeats}; workers: {workers}")
    _print_measurement(measurement, args.repeats, "grade" in edges.columns)
    print("Budapest-scale estimate (linear extrapolation, not a forecast):")
    print(f"  Stations: {projected_stations:,}")
    print(
        f"  All possible directed pairs (upper bound): "
        f"{estimate_directed_pair_count(projected_stations):,}"
    )
    print(f"  Baseline pairs: {projected_pairs:,} ({pair_source})")
    if measurement.cold_seconds_per_pair is None:
        print("  Estimated cold runtime: n/a (no fixture pairs routed)")
    else:
        estimated = measurement.cold_seconds_per_pair * projected_pairs
        print(f"  Estimated cold runtime: {estimated:.1f} s")
    if measurement.warm_seconds_per_pair is None:
        print("  Estimated warm runtime: n/a (no fixture pairs routed)")
    else:
        estimated = measurement.warm_seconds_per_pair * projected_pairs
        print(f"  Estimated warm runtime: {estimated:.1f} s")
    print("  Estimate excludes graph-size/path-complexity differences.")


if __name__ == "__main__":
    main()
