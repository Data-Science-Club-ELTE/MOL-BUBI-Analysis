#!/usr/bin/env python3
"""Build the routes table from the frozen edges, stations, and trip matrix.

The router groups pairs by origin, but the 126,380-pair build still takes minutes,
so this is a separate command instead of a `run_pipeline.py` stage. The pipeline
validates the resulting table and runs the stages that consume it.

    .venv/bin/python scripts/build_routes.py

Outputs come from config/default_config.yaml: `data/processed/routes.parquet`.
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path
from typing import Any

import geopandas as gpd
import pandas as pd
import yaml

from bubi.contracts.io import load_contract_table, save_contract_table
from bubi.routing import DEFAULT_NO_LANE_PENALTY, build_graph, route_station_pairs

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = REPO_ROOT / "config" / "default_config.yaml"
PROCESSED = "data/processed"


def build_routes(
    edges: gpd.GeoDataFrame,
    stations: pd.DataFrame,
    trips: pd.DataFrame,
    *,
    alpha: float,
    no_lane_penalty: float = DEFAULT_NO_LANE_PENALTY,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Route every trip pair and return the routes table with its report."""
    graph = build_graph(edges, alpha=alpha, no_lane_penalty=no_lane_penalty)
    return route_station_pairs(
        graph,
        trips,
        stations,
        alpha=alpha,
        edges=edges,
        no_lane_penalty=no_lane_penalty,
    )


def write_routes(routes: pd.DataFrame, path: Path) -> None:
    """Validate and write the routes table atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        save_contract_table(routes, "routes", tmp, compression="zstd")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)

    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    network = config["network"]
    alpha = float(network["uphill_penalty_alpha"])
    no_lane_penalty = float(network.get("no_lane_penalty", DEFAULT_NO_LANE_PENALTY))
    processed = REPO_ROOT / config["paths"]["data_processed_dir"]

    edges = load_contract_table("edges", processed / "edges.parquet")
    stations = load_contract_table("stations", processed / "stations.parquet")
    trips = load_contract_table("trip_matrix", processed / "trip_matrix.parquet")
    print(
        f"routing {len(trips):,} pairs with alpha={alpha:g}, "
        f"no_lane_penalty={no_lane_penalty:g} on {edges.shape[0]:,} directed edges"
    )

    started = time.perf_counter()
    routes, report = build_routes(
        edges, stations, trips, alpha=alpha, no_lane_penalty=no_lane_penalty
    )
    elapsed = time.perf_counter() - started
    write_routes(routes, processed / "routes.parquet")

    for key, value in report.items():
        print(f"{key}: {value}")
    print(
        f"wrote {str((processed / 'routes.parquet').relative_to(REPO_ROOT))}: "
        f"{len(routes):,} rows in {elapsed:.1f} s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
