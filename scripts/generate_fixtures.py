#!/usr/bin/env python3
"""Generate small, self-contained mock fixtures for Budapest Belváros.

Allows all team members to develop and unit-test modules in isolation without
waiting for real BKK API keys, OSMnx downloads, or WorldPop rasters.
"""

from pathlib import Path

import geopandas as gpd
import h3
import pandas as pd
import yaml
from shapely.geometry import LineString

from bubi.contracts.io import save_contract_table
from bubi.corridors import (
    calculate_edge_route_volumes,
    detect_gaps_and_score_edges,
    merge_edges_into_corridors,
)
from bubi.demand.gravity import generate_synthetic_trips
from bubi.routing import build_graph, route_station_pairs
from bubi.stations.selector import (
    compute_lane_connectivity,
    filter_candidate_cells,
    select_proposed_stations,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "default_config.yaml"
SCENARIOS = ("baseline", "lane_aware", "population_only")

# Proposed stations can sit more than 1 km from a node in this small fixture graph.
# Real routing uses the 200 m default; the fixture routes them to the nearest node.
FIXTURE_SNAP_DISTANCE_M = 2000.0


def _build_station_candidates(
    stations: pd.DataFrame,
    population: pd.DataFrame,
    edges: gpd.GeoDataFrame,
    config: dict,
) -> pd.DataFrame:
    """Station candidates produced by the stations module, not typed by hand."""
    scoring = config["station_scoring"]
    pool = filter_candidate_cells(
        population,
        stations,
        scoring["walk_coverage_threshold_m"],
        config["demand"]["population_threshold_per_cell"],
    )
    connectivity = compute_lane_connectivity(
        sorted(pool["cell_id"]), edges, stations, reach_m=scoring["R"]
    )
    pool["lane_connectivity"] = pool["cell_id"].map(connectivity)

    frames = [
        select_proposed_stations(pool, scenario, scoring["candidate_n"], scoring["min_spacing_m"])
        for scenario in SCENARIOS[1:]
    ]
    return pd.concat(frames, ignore_index=True)


def _scenario_stations(
    stations: pd.DataFrame, candidates: pd.DataFrame, scenario: str
) -> pd.DataFrame:
    """Existing stations plus the selected proposed stations of one scenario."""
    if scenario == "baseline":
        return stations.copy()

    chosen = candidates[(candidates["scenario"] == scenario) & candidates["rank"].notna()]
    chosen = chosen.sort_values("rank")
    proposed = []
    for cell_id in chosen["cell_id"]:
        lat, lon = h3.cell_to_latlng(cell_id)
        proposed.append(
            {
                "station_id": f"new:{cell_id}",
                "name": f"Proposed station {cell_id}",
                "lat": lat,
                "lon": lon,
            }
        )
    return pd.concat([stations, pd.DataFrame(proposed)], ignore_index=True)


def _build_trip_matrices(
    stations: pd.DataFrame, candidates: pd.DataFrame, population: pd.DataFrame
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """One gravity-model trip matrix per scenario, with that scenario's station set."""
    matrices: dict[str, pd.DataFrame] = {}
    station_sets: dict[str, pd.DataFrame] = {}
    for scenario in SCENARIOS:
        scenario_stations = _scenario_stations(stations, candidates, scenario)
        station_sets[scenario] = scenario_stations
        matrices[scenario] = generate_synthetic_trips(
            scenario_stations, population, scenario=scenario
        )
    return matrices, station_sets


def _build_routes(
    edges: gpd.GeoDataFrame,
    station_sets: dict[str, pd.DataFrame],
    matrices: dict[str, pd.DataFrame],
) -> pd.DataFrame:
    """Route every trip pair, so route totals match the scenario trip matrix."""
    graph = build_graph(edges)
    route_cache: dict[tuple[str, str], list[str]] = {}
    frames = []
    for scenario in SCENARIOS:
        routes, _ = route_station_pairs(
            graph,
            matrices[scenario],
            station_sets[scenario],
            edges=edges,
            route_cache=route_cache,
            max_snap_distance_m=FIXTURE_SNAP_DISTANCE_M,
        )
        frames.append(routes)
    return pd.concat(frames, ignore_index=True)


def generate_all_fixtures(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Generating contract fixtures in {output_dir}...")

    # 1. Stations (Futár snapshot) - Central Budapest
    stations_data = [
        {"station_id": "futar_001", "name": "Deák Ferenc tér", "lat": 47.4979, "lon": 19.0541},
        {"station_id": "futar_002", "name": "Kálvin tér", "lat": 47.4893, "lon": 19.0617},
        {"station_id": "futar_003", "name": "Oktogon", "lat": 47.5058, "lon": 19.0632},
        {"station_id": "futar_004", "name": "Fővám tér", "lat": 47.4862, "lon": 19.0558},
        {"station_id": "futar_005", "name": "Blaha Lujza tér", "lat": 47.4962, "lon": 19.0706},
    ]
    df_stations = pd.DataFrame(stations_data)
    save_contract_table(df_stations, "stations", output_dir / "sample_stations.parquet")

    # 2. Population (H3 res 9 cells)
    # Valid H3 res 9 indices around central Budapest (covering the station coordinates)
    h3_cells = [
        "891e037aacfffff",  # Deák Ferenc tér (47.4979, 19.0541)
        "891e037aa63ffff",  # Kálvin tér (47.4893, 19.0617)
        "891e037aa87ffff",  # Oktogon (47.5058, 19.0632)
        "891e03781b7ffff",  # Fővám tér (47.4862, 19.0558)
        "891e037aa3bffff",  # Blaha Lujza tér (47.4962, 19.0706)
        "891e037aa0bffff",  # Astoria (47.4943, 19.0595)
        "891e037ae63ffff",  # Kossuth Lajos tér / Parlament (47.5072, 19.0460)
        "891e037aa4bffff",  # Ferenciek tere (47.4907, 19.0514)
    ]
    pop_data = [
        {"cell_id": h3_cells[0], "population": 420.0},
        {"cell_id": h3_cells[1], "population": 610.0},
        {"cell_id": h3_cells[2], "population": 315.0},
        {"cell_id": h3_cells[3], "population": 520.0},
        {"cell_id": h3_cells[4], "population": 890.0},
        {"cell_id": h3_cells[5], "population": 380.0},
        {"cell_id": h3_cells[6], "population": 710.0},
        {"cell_id": h3_cells[7], "population": 250.0},
    ]
    df_population = pd.DataFrame(pop_data)
    save_contract_table(df_population, "population", output_dir / "sample_population.parquet")

    # 3. Directed Edges (OSM street graph snippet)
    edges_data = [
        {
            "edge_id": "n1-n2-0",
            "osm_way_id": 1001,
            "length_m": 450.0,
            "has_dedicated_lane": True,  # has bike lane
            "geometry": LineString([(19.0541, 47.4979), (19.0617, 47.4893)]),
        },
        {
            "edge_id": "n2-n1-0",
            "osm_way_id": 1001,
            "length_m": 450.0,
            "has_dedicated_lane": False,  # lane missing in reverse direction
            "geometry": LineString([(19.0617, 47.4893), (19.0541, 47.4979)]),
        },
        {
            "edge_id": "n1-n3-0",
            "osm_way_id": 1002,
            "length_m": 720.0,
            "has_dedicated_lane": False,  # missing lane
            "geometry": LineString([(19.0541, 47.4979), (19.0632, 47.5058)]),
        },
        {
            "edge_id": "n3-n1-0",
            "osm_way_id": 1002,
            "length_m": 720.0,
            "has_dedicated_lane": False,  # missing lane
            "geometry": LineString([(19.0632, 47.5058), (19.0541, 47.4979)]),
        },
        {
            "edge_id": "n2-n4-0",
            "osm_way_id": 1003,
            "length_m": 380.0,
            "has_dedicated_lane": True,  # has lane
            "geometry": LineString([(19.0617, 47.4893), (19.0558, 47.4862)]),
        },
        {
            "edge_id": "n4-n2-0",
            "osm_way_id": 1003,
            "length_m": 380.0,
            "has_dedicated_lane": True,  # has lane
            "geometry": LineString([(19.0558, 47.4862), (19.0617, 47.4893)]),
        },
        {
            "edge_id": "n1-n5-0",
            "osm_way_id": 1004,
            "length_m": 950.0,
            "has_dedicated_lane": False,  # missing lane
            "geometry": LineString([(19.0541, 47.4979), (19.0706, 47.4962)]),
        },
        {
            "edge_id": "n5-n1-0",
            "osm_way_id": 1004,
            "length_m": 950.0,
            "has_dedicated_lane": False,  # missing lane
            "geometry": LineString([(19.0706, 47.4962), (19.0541, 47.4979)]),
        },
    ]
    gdf_edges = gpd.GeoDataFrame(edges_data, crs="EPSG:4326")
    save_contract_table(gdf_edges, "edges", output_dir / "sample_edges.parquet")

    # 4. Station Candidates, selected by the stations module from the fixture inputs.
    config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    df_candidates = _build_station_candidates(df_stations, df_population, gdf_edges, config)
    save_contract_table(
        df_candidates, "station_candidates", output_dir / "sample_station_candidates.parquet"
    )

    # 5. Trip matrices: one gravity-model run per scenario and station set.
    matrices, station_sets = _build_trip_matrices(df_stations, df_candidates, df_population)
    df_trip_matrix = pd.concat(matrices.values(), ignore_index=True)
    save_contract_table(df_trip_matrix, "trip_matrix", output_dir / "sample_trip_matrix.parquet")

    # 6. Routes: every trip pair is routed, so route totals match the trip matrix.
    df_routes = _build_routes(gdf_edges, station_sets, matrices)
    save_contract_table(df_routes, "routes", output_dir / "sample_routes.parquet")

    # 7. Edge scores and corridors use the same implementation as the pipeline.
    df_edge_volumes = calculate_edge_route_volumes(df_routes)
    df_edge_scores = detect_gaps_and_score_edges(gdf_edges, df_edge_volumes)
    save_contract_table(df_edge_scores, "edge_scores", output_dir / "sample_edge_scores.parquet")

    # 8. Corridors are derived from the generated edge scores.
    df_corridors = merge_edges_into_corridors(gdf_edges, df_edge_scores)
    save_contract_table(df_corridors, "corridors", output_dir / "sample_corridors.parquet")

    print(f"All 7 contract tables + trip matrix generated successfully in {output_dir}.")


if __name__ == "__main__":
    import sys

    target_dir = Path("tests/fixtures") if len(sys.argv) < 2 else Path(sys.argv[1])
    generate_all_fixtures(target_dir)
