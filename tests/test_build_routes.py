"""Tests for the standalone routes builder."""

import importlib.util
import sys
from pathlib import Path

import pandas as pd

from bubi.contracts.io import load_contract_table
from bubi.contracts.schemas import RoutesSchema
from bubi.corridors import calculate_edge_route_volumes

ROOT = Path(__file__).parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look the module up while it is loading
    spec.loader.exec_module(module)
    return module


br = _load_script("build_routes")


def test_build_routes_on_fixtures():
    edges = load_contract_table("edges", FIXTURES / "sample_edges.parquet")
    stations = load_contract_table("stations", FIXTURES / "sample_stations.parquet")
    trips = load_contract_table("trip_matrix", FIXTURES / "sample_trip_matrix.parquet")
    trips = trips[trips["scenario"] == "baseline"]

    routes, report = br.build_routes(edges, stations, trips, alpha=3.0)

    validated = RoutesSchema.validate(routes)
    assert not validated.empty
    assert set(validated["scenario"]) == {"baseline"}
    assert validated["route_type"].eq("synthetic").all()
    assert validated["edges"].str.startswith("[").all()
    assert not calculate_edge_route_volumes(validated).empty
    assert report["total_pairs"] == len(trips)
    assert report["routed_pairs"] == len(validated)


def test_available_workers_follows_the_cpu_count(monkeypatch):
    """The default worker count is read from the CPU, never hard-coded."""
    monkeypatch.setattr(br.os, "process_cpu_count", lambda: 8, raising=False)
    assert br.available_workers() == 8

    monkeypatch.setattr(br.os, "process_cpu_count", lambda: None, raising=False)
    assert br.available_workers() == 1


def test_write_routes_round_trips_through_the_schema(tmp_path):
    routes = load_contract_table("routes", FIXTURES / "sample_routes.parquet")
    path = tmp_path / "routes.parquet"

    br.write_routes(routes, path)

    loaded = load_contract_table("routes", path)
    pd.testing.assert_frame_equal(loaded, RoutesSchema.validate(routes))
