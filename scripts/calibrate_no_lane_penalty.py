#!/usr/bin/env python3
"""Sweep the no-lane routing penalty and score the trade-off on a sample.

The production router adds no_lane_penalty as a relative cost on edges without a
dedicated bike lane. This script routes a fixed sample of origins at several
penalties and reports, for each value:

- how much route length still runs on a non-lane edge with a dedicated edge within
  30 m in the same direction (the parallel-lane mismatch proxy), and
- how much longer the chosen routes are than the no-penalty shortest paths.

It then recommends the smallest penalty that removes most of the mismatch without
exceeding the detour limits. The result is a sample estimate, not a proof.

    .venv/bin/python scripts/calibrate_no_lane_penalty.py
    .venv/bin/python scripts/calibrate_no_lane_penalty.py --origins 8 --workers 4
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import random
import time
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import yaml

from bubi.contracts.io import load_contract_table
from bubi.routing.router import build_graph, compute_edge_weight, route_station_pairs
from bubi.routing.snapping import snap_stations

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = REPO_ROOT / "config" / "default_config.yaml"
DEFAULT_GRID = "0,0.02,0.03,0.05,0.075,0.10,0.15"
# Stations around the Bajcsy-Zsilinszky example and the adjacent corridors.
KNOWN_ORIGINS = ("8922", "8961", "8957", "7513", "8960", "9198")
PARALLEL_DISTANCE_M = 30.0
PARALLEL_BEARING_DEG = 30.0
MIN_EDGE_LENGTH_M = 20.0


def _bearing(geometry) -> float:
    """Compass bearing of a LineString in a projected CRS."""
    if geometry.geom_type == "MultiLineString":
        line = geometry.geoms[0]
    else:
        line = geometry
    coords = list(line.coords)
    if len(coords) < 2:
        return 0.0
    dx = coords[-1][0] - coords[0][0]
    dy = coords[-1][1] - coords[0][1]
    if dx == 0 and dy == 0:
        return 0.0
    return math.degrees(math.atan2(dx, dy)) % 360.0


def _bearing_difference(left: float, right: float) -> float:
    difference = abs(left - right) % 360.0
    return min(difference, 360.0 - difference)


def _sample_origins(stations: pd.DataFrame, count: int, seed: int) -> list[str]:
    """Known problem corridors plus a random spread over the station table."""
    available = [str(value) for value in stations["station_id"]]
    known = [station for station in KNOWN_ORIGINS if station in set(available)]
    remaining = [station for station in available if station not in set(known)]
    random_part = random.Random(seed).sample(remaining, max(0, count - len(known)))
    return known + random_part


def _set_weights(graph, alpha: float, penalty: float) -> None:
    for _u, _v, data in graph.edges(data=True):
        data["weight"] = compute_edge_weight(
            data["length_m"],
            data["grade"],
            alpha,
            has_dedicated_lane=bool(data.get("has_dedicated_lane", False)),
            no_lane_penalty=penalty,
        )


def _node_trips(snapped: pd.DataFrame, origins: list[str]) -> pd.DataFrame:
    node_of = dict(zip(snapped["station_id"], snapped["node_id"]))
    destinations = [node for node in node_of.values() if node is not None]
    rows: list[dict[str, Any]] = []
    for origin in origins:
        source = node_of.get(origin)
        if source is None:
            continue
        for destination in destinations:
            if destination == source:
                continue
            rows.append(
                {
                    "scenario": "baseline",
                    "start_station_id": source,
                    "end_station_id": destination,
                    "trip_count": 1.0,
                }
            )
    trips = pd.DataFrame(rows).drop_duplicates(["start_station_id", "end_station_id"])
    return trips.reset_index(drop=True)


def _route_lengths(routes: pd.DataFrame, length_by_id: dict[str, float]) -> pd.DataFrame:
    rows = []
    for _, row in routes.iterrows():
        edge_ids = json.loads(row["edges"])
        length = sum(length_by_id.get(edge_id, 0.0) for edge_id in edge_ids)
        rows.append(
            {
                "start": str(row["start_station_id"]),
                "end": str(row["end_station_id"]),
                "length_m": length,
                "trip_count": float(row["trip_count"]),
            }
        )
    return pd.DataFrame(rows)


def _parallel_lengths(
    routes: pd.DataFrame, length_by_id: dict[str, float], flagged: set[str]
) -> pd.DataFrame:
    rows = []
    for _, row in routes.iterrows():
        edge_ids = json.loads(row["edges"])
        total = sum(length_by_id.get(edge_id, 0.0) for edge_id in edge_ids)
        parallel = sum(length_by_id.get(edge_id, 0.0) for edge_id in edge_ids if edge_id in flagged)
        rows.append(
            {
                "start": str(row["start_station_id"]),
                "end": str(row["end_station_id"]),
                "length_m": total,
                "parallel_m": parallel,
                "trip_count": float(row["trip_count"]),
            }
        )
    return pd.DataFrame(rows)


def _find_parallel_edges(edges: gpd.GeoDataFrame, used_ids: set[str]) -> set[str]:
    """Non-lane edges with a same-direction dedicated edge within 30 m."""
    candidates = edges[
        edges["edge_id"].isin(used_ids)
        & ~edges["has_dedicated_lane"]
        & (edges["length_m"] >= MIN_EDGE_LENGTH_M)
    ][["edge_id", "length_m", "geometry"]].to_crs(23700)
    dedicated = edges[edges["has_dedicated_lane"] & (edges["length_m"] >= MIN_EDGE_LENGTH_M)][
        ["edge_id", "geometry"]
    ].to_crs(23700)

    if candidates.empty or dedicated.empty:
        return set()

    candidates["bearing"] = candidates.geometry.map(_bearing)
    dedicated["bearing"] = dedicated.geometry.map(_bearing)
    joined = gpd.sjoin(
        candidates[["edge_id", "bearing", "geometry"]],
        dedicated[["edge_id", "bearing", "geometry"]],
        how="inner",
        predicate="dwithin",
        distance=PARALLEL_DISTANCE_M,
    )
    if joined.empty:
        return set()
    difference = (joined["bearing_left"] - joined["bearing_right"]).abs() % 360.0
    difference = np.minimum(difference, 360.0 - difference)
    return set(joined.loc[difference <= PARALLEL_BEARING_DEG, "edge_id_left"])


def _metrics(
    routes: pd.DataFrame,
    baseline_lengths: dict[tuple[str, str], float],
    length_by_id: dict[str, float],
    flagged: set[str],
) -> dict[str, float]:
    scored = _parallel_lengths(routes, length_by_id, flagged)
    scored["baseline_m"] = [
        baseline_lengths.get((start, end), np.nan)
        for start, end in zip(scored["start"], scored["end"])
    ]
    scored = scored[scored["baseline_m"].notna()]
    if scored.empty:
        return {"routed_pairs": 0.0}
    scored["delta_m"] = scored["length_m"] - scored["baseline_m"]
    scored["delta_pct"] = 100.0 * scored["delta_m"] / scored["baseline_m"].replace(0, np.nan)
    total_m = float(scored["length_m"].sum())
    parallel_m = float(scored["parallel_m"].sum())
    weights = scored["trip_count"].to_numpy()
    weighted_parallel = float(
        100.0
        * np.average(scored["parallel_m"], weights=weights)
        / max(np.average(scored["length_m"], weights=weights), 1e-9)
    )
    return {
        "routed_pairs": float(len(scored)),
        "parallel_share_pct": 100.0 * parallel_m / total_m if total_m else 0.0,
        "parallel_km": parallel_m / 1000.0,
        "median_detour_m": float(scored["delta_m"].median()),
        "p95_detour_m": float(scored["delta_m"].quantile(0.95)),
        "max_detour_m": float(scored["delta_m"].max()),
        "p95_detour_pct": float(scored["delta_pct"].quantile(0.95)),
        "share_detour_gt_100m_pct": float((scored["delta_m"] > 100.0).mean() * 100.0),
        "changed_share_pct": float((scored["delta_m"].abs() > 1.0).mean() * 100.0),
        "weighted_parallel_share_pct": weighted_parallel,
    }


def _choose(rows: pd.DataFrame, max_p95_pct: float, max_detour_m: float) -> tuple[float, str]:
    eligible = rows[
        (rows["p95_detour_pct"] <= max_p95_pct) & (rows["max_detour_m"] <= max_detour_m)
    ]
    if eligible.empty:
        best = rows.sort_values(["weighted_parallel_share_pct", "penalty"]).iloc[0]
        return float(best["penalty"]), "no value met the detour limits; lowest mismatch shown"
    best = eligible.sort_values(["weighted_parallel_share_pct", "penalty"]).iloc[0]
    return float(best["penalty"]), "lowest mismatch inside the detour limits"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--origins", type=int, default=12, help="number of sample origins")
    parser.add_argument("--grid", default=DEFAULT_GRID, help="comma-separated penalties")
    parser.add_argument("--workers", type=int, default=4, help="routing worker processes")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-p95-pct", type=float, default=2.0)
    parser.add_argument("--max-detour-m", type=float, default=300.0)
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "outputs" / "exports" / "no_lane_penalty_sweep.csv",
    )
    args = parser.parse_args(argv)

    logging.getLogger("bubi.routing").setLevel(logging.ERROR)
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    network = config["network"]
    alpha = float(network["uphill_penalty_alpha"])
    current = float(network.get("no_lane_penalty", 0.05))
    processed = REPO_ROOT / config["paths"]["data_processed_dir"]

    penalties = sorted({float(value) for value in args.grid.split(",")} | {0.0, current})
    edges = load_contract_table("edges", processed / "edges.parquet")
    stations = load_contract_table("stations", processed / "stations.parquet")
    length_by_id = dict(zip(edges["edge_id"], edges["length_m"].astype(float)))

    snapped = snap_stations(stations, edges)
    origins = _sample_origins(stations, args.origins, args.seed)
    trips = _node_trips(snapped, origins)
    node_ids = sorted({str(node) for node in snapped["node_id"].dropna()})
    node_stations = pd.DataFrame({"station_id": node_ids})
    print(
        f"{len(origins)} origins, {len(trips):,} pairs, "
        f"grid={[round(p, 3) for p in penalties]}, workers={args.workers}"
    )

    started = time.perf_counter()
    graph = build_graph(edges, alpha=alpha, no_lane_penalty=0.0)
    print(f"graph ready in {time.perf_counter() - started:.1f} s")

    routes_by_penalty: dict[float, pd.DataFrame] = {}
    for penalty in penalties:
        started = time.perf_counter()
        _set_weights(graph, alpha, penalty)
        routes, report = route_station_pairs(
            graph,
            trips,
            node_stations,
            alpha=alpha,
            edges=None,
            no_lane_penalty=penalty,
            workers=args.workers,
        )
        routes_by_penalty[penalty] = routes
        print(
            f"  p={penalty:g}: {report['routed_pairs']:,} pairs, "
            f"{time.perf_counter() - started:.1f} s"
        )

    baseline = _route_lengths(routes_by_penalty[0.0], length_by_id)
    baseline_lengths = dict(zip(zip(baseline["start"], baseline["end"]), baseline["length_m"]))

    used_ids: set[str] = set()
    for routes in routes_by_penalty.values():
        for value in routes["edges"]:
            used_ids.update(json.loads(value))
    flagged = _find_parallel_edges(edges, used_ids)
    print(f"parallel opportunities: {len(flagged):,} directed edges in the sample")

    rows = []
    for penalty, routes in routes_by_penalty.items():
        metrics = _metrics(routes, baseline_lengths, length_by_id, flagged)
        rows.append({"penalty": penalty, **metrics})
    table = pd.DataFrame(rows).sort_values("penalty")

    display = table[
        [
            "penalty",
            "parallel_share_pct",
            "weighted_parallel_share_pct",
            "median_detour_m",
            "p95_detour_m",
            "p95_detour_pct",
            "max_detour_m",
            "changed_share_pct",
        ]
    ].copy()
    display["penalty"] = display["penalty"].map(lambda value: f"{value:g}")
    print()
    print(
        display.to_string(
            index=False,
            formatters={"penalty": "{}".format},
            float_format=lambda value: f"{value:,.2f}",
        )
    )

    chosen, reason = _choose(table, args.max_p95_pct, args.max_detour_m)
    print()
    print(f"Current config: {current:g}")
    print(f"Recommended: {chosen:g} ({reason})")
    print(f"Detour limits: p95 <= {args.max_p95_pct:g} percent and max <= {args.max_detour_m:g} m")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.output, index=False)
    print(f"wrote {args.output.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
