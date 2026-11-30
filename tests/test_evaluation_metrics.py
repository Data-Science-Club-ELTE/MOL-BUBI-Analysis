"""Tests for scripts/compute_evaluation_metrics.py (issue #75)."""

import importlib.util
import sys
from pathlib import Path

import h3
import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
REPORT = ROOT / "docs" / "evaluation_report.md"


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


em = _load_script("compute_evaluation_metrics")


@pytest.fixture(scope="module")
def config():
    return yaml.safe_load((ROOT / "config" / "default_config.yaml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def fixture_result(config):
    return em.compute_metrics(em.load_tables(FIXTURES), config)


def _station(cell: str) -> dict:
    lat, lon = h3.cell_to_latlng(cell)
    return {"station_id": cell, "name": cell, "lat": lat, "lon": lon}


def test_newly_served_counts_each_cell_once_and_skips_covered_cells():
    origin = h3.latlng_to_cell(47.4979, 19.0541, 9)
    far_a = sorted(h3.grid_ring(origin, 6))[0]
    # Neighbouring resolution-9 centres in Budapest are 343-361 m apart, so pick the
    # neighbour that is measurably inside 350 m of far_a.
    ring = sorted(h3.grid_ring(far_a, 1))
    distances = em.nearest_station_distance_m(ring, pd.DataFrame([_station(far_a)]))
    far_b = ring[int(distances.argmin())]
    assert distances.min() <= 350.0
    unserved = sorted(h3.grid_ring(origin, 12))[0]

    population = pd.DataFrame(
        {"cell_id": [origin, far_a, far_b, unserved], "population": [1000.0, 30.0, 40.0, 700.0]}
    )
    stations = pd.DataFrame([_station(origin)])
    # A proposal in the existing station's own cell serves nobody new.
    proposals = [origin, far_a, far_b]
    candidates = pd.DataFrame(
        {
            "scenario": [s for s in em.EXPANSION for _ in proposals],
            "cell_id": proposals * len(em.EXPANSION),
            "rank": list(range(1, len(proposals) + 1)) * len(em.EXPANSION),
        }
    )

    coverage = em.coverage_by_scenario(population, stations, candidates, 350.0)

    newly = coverage.loc[coverage["new_lane_aware"], "population"].sum()
    # far_a + far_b; far_b once although both proposals reach it, and origin not at all
    # because the existing station already covers it.
    assert newly == 70.0
    assert coverage["existing"].tolist() == [True, False, False, False]


def test_unselected_candidates_are_not_proposed():
    cell = h3.latlng_to_cell(47.4979, 19.0541, 9)
    candidates = pd.DataFrame(
        {"scenario": ["lane_aware"], "cell_id": [cell], "rank": pd.array([None], dtype="Int64")}
    )
    assert em.proposed_points(candidates, "lane_aware").empty


def test_fixture_metrics(fixture_result):
    sc = fixture_result["scenarios"]
    assert sc["baseline"]["newly_served"] == 0.0
    for scenario in em.EXPANSION:
        # Both strategies propose the same two fixture cells (380 + 710 residents).
        assert sc[scenario]["newly_served"] == 1090.0
        assert sc[scenario]["n_proposed"] == 2
        assert sc[scenario]["per_station_config"] == pytest.approx(109.0)
        assert sc[scenario]["per_station_actual"] == pytest.approx(545.0)
    assert sc["baseline"]["corridor_m"] == pytest.approx(2120.0)
    assert sc["lane_aware"]["per_km"] == pytest.approx(1090 / 0.72)
    # The routes fixture holds only new-station trips for the expansion scenarios.
    assert sc["lane_aware"]["added_trips"] == pytest.approx(95.0 - 625.0)
    assert sc["baseline"]["routing"]["unroutable_pairs"] == 0
    assert sc["lane_aware"]["routing"] is None
    assert fixture_result["jaccard"][("lane_aware", "population_only")] == 0.0
    assert fixture_result["jaccard"][("baseline", "lane_aware")] == pytest.approx(1 / 3)
    assert fixture_result["robust_share"] == 0.0
    # The stations module picks a third cell that the hand-typed fixture lacks (PR #98).
    assert len(fixture_result["reselected"]["cells"]) == 3
    assert fixture_result["reselected"]["newly_served"] == 1340.0


def test_unknown_corridor_edge_raises(config):
    tables = em.load_tables(FIXTURES)
    tables["edges"] = tables["edges"][tables["edges"]["edge_id"] != "n1-n5-0"]
    with pytest.raises(ValueError, match="unknown edges"):
        em.compute_metrics(tables, config)


def test_report_holds_current_script_output(fixture_result):
    """docs/evaluation_report.md must carry the tables the script prints today."""
    assert em.format_report(fixture_result) in REPORT.read_text(encoding="utf-8")
