#!/usr/bin/env python3
"""Build the routes table from the frozen edges, stations, and trip matrix.

The router groups pairs by origin, but the 126,380-pair build still takes minutes,
so this is a separate command instead of a `run_pipeline.py` stage. The pipeline
validates the resulting table and runs the stages that consume it.

    .venv/bin/python scripts/build_routes.py            # every core
    .venv/bin/python scripts/build_routes.py --workers 2

Outputs come from config/default_config.yaml: `data/processed/routes.parquet`.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable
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
    workers: int = 1,
    progress: Callable[[int, int], None] | None = None,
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
        workers=workers,
        progress=progress,
    )


def available_workers() -> int:
    """One worker per CPU core this process may use.

    ``os.process_cpu_count`` honours CPU affinity and cgroup quotas, so a container or a
    taskset run gets its real allowance; ``os.cpu_count`` is the fallback on Python before 3.13.
    """
    counter = getattr(os, "process_cpu_count", os.cpu_count)
    return max(1, counter() or 1)


def progress_printer(started: float) -> Callable[[int, int], None]:
    """Return a callback that redraws a one-line percentage as sources finish."""
    last_percent = -1

    def show(done: int, total: int) -> None:
        nonlocal last_percent
        percent = 100.0 * done / total
        if done < total and int(percent) == last_percent:
            return
        last_percent = int(percent)
        elapsed = time.perf_counter() - started
        print(
            f"\r  routing {percent:5.1f}% ({done}/{total} sources, {elapsed:.0f} s)",
            end="" if done < total else "\n",
            file=sys.stderr,
            flush=True,
        )

    return show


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
    parser.add_argument(
        "--workers",
        type=int,
        default=0,
        help="worker processes (0 = one per CPU core, 1 = serial)",
    )
    args = parser.parse_args(argv)
    workers = args.workers or available_workers()
    if workers < 1:
        parser.error("--workers must be 0 (auto) or a positive count")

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
        f"no_lane_penalty={no_lane_penalty:g} on {edges.shape[0]:,} directed edges "
        f"using {workers} worker process(es)"
    )

    started = time.perf_counter()
    routes, report = build_routes(
        edges,
        stations,
        trips,
        alpha=alpha,
        no_lane_penalty=no_lane_penalty,
        workers=workers,
        progress=progress_printer(started),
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
