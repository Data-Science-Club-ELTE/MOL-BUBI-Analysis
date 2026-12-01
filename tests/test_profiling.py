"""Tests for the profiling quality checks (issue #17) and the traceability report (#56)."""

import shutil
from dataclasses import replace

import pandas as pd
import pandera.errors
import pytest

from bubi.profiling import build_quality_report, profile_dataset
from bubi.profiling.profiler import (
    MISMATCH,
    NOT_CHECKED,
    SYNTHETIC_LABEL,
    TABLE_OWNERS,
    TRACEABILITY_REQUIRED_TABLES,
    TRACEABILITY_TABLES,
    generate_traceability_report,
    load_traceability_inputs,
)
from bubi.stations.selector import compute_lane_connectivity, select_proposed_stations


def _status(profile, check_name):
    return next(c["status"] for c in profile["checks"] if c["check"] == check_name)


def _failed(profile):
    return {c["check"] for c in profile["checks"] if c["status"] == "fail"}


# ------------------------------------------------------------------ stations
def test_summary_fields_are_kept():
    df = pd.DataFrame({"a": [1, None]})
    summary = profile_dataset(df, "other")
    assert summary["rows"] == 2
    assert summary["columns"] == ["a"]
    assert summary["null_counts"] == {"a": 1}
    assert summary["checks"] == []


def test_clean_stations_pass():
    df = pd.DataFrame(
        {
            "station_id": ["1", "2"],
            "name": ["A", "B"],
            "lat": [47.50, 47.51],
            "lon": [19.04, 19.05],
        }
    )
    profile = profile_dataset(df, "stations", reference_count=2)
    assert _failed(profile) == set()


def test_station_problems_are_flagged():
    df = pd.DataFrame(
        {
            "station_id": ["1", "1", "3"],
            "name": ["A", "A", "C"],
            "lat": [47.50, 47.50, 47.90],  # station 3 is north of Budapest
            "lon": [19.04, 19.04, 19.05],
        }
    )
    profile = profile_dataset(df, "stations", reference_count=704)
    assert _failed(profile) == {
        "Coordinates inside Budapest bounding box",
        "No duplicate station IDs",
        "No duplicate locations (same lat/lon to ~1 m)",
        "Station count vs. Futár",
    }


def test_station_count_unresolved_without_reference():
    df = pd.DataFrame({"station_id": ["1"], "name": ["A"], "lat": [47.5], "lon": [19.0]})
    profile = profile_dataset(df, "stations")
    assert _status(profile, "Station count vs. Futár") == "unresolved"


# ---------------------------------------------------------------- population
def test_population_problems_are_flagged():
    h3 = pytest.importorskip("h3")
    good = h3.latlng_to_cell(47.4979, 19.0541, 9)
    wrong_res = h3.latlng_to_cell(47.4979, 19.0541, 8)
    df = pd.DataFrame(
        {"cell_id": [good, wrong_res, "not-a-cell"], "population": [100.0, -5.0, 10.0]}
    )
    profile = profile_dataset(df, "population")
    assert _failed(profile) == {
        "No negative population values",
        "Cell IDs are valid H3 resolution 9",
    }


def test_population_total_compared_with_official_figure():
    h3 = pytest.importorskip("h3")
    cell = h3.latlng_to_cell(47.4979, 19.0541, 9)
    df = pd.DataFrame({"cell_id": [cell], "population": [950.0]})
    near = profile_dataset(df, "population", reference_total=1000.0)  # -5%
    far = profile_dataset(df, "population", reference_total=2000.0)  # -52.5%
    assert _status(near, "Total population vs. official figure") == "pass"
    assert _status(far, "Total population vs. official figure") == "fail"
    assert _status(profile_dataset(df, "population"), "Total population vs. official figure") == (
        "unresolved"
    )


# --------------------------------------------------------------------- edges
def test_edge_problems_are_flagged():
    df = pd.DataFrame(
        {
            "edge_id": ["1-2-0", "1-2-0", "2-3-0"],
            "length_m": [100.0, 100.0, 0.0],
            "has_dedicated_lane": [True, False, False],
        }
    )
    assert _failed(profile_dataset(df, "edges")) == {
        "No duplicate edge_id",
        "No zero or negative lengths",
    }


def test_lane_share_per_direction():
    df = pd.DataFrame(
        {
            "edge_id": ["1-2-0", "2-1-0", "1-3-0", "3-1-0", "2-4-0", "4-2-0", "5-6-0"],
            "length_m": [100.0] * 7,
            "has_dedicated_lane": [True, False, False, False, True, True, True],
        }
    )
    checks = {c["check"]: c["detail"] for c in profile_dataset(df, "edges")["checks"]}
    assert checks["Share of directed edges with a dedicated lane"].startswith("4 of 7 edges")
    assert checks["Lane per direction on two-way streets"] == (
        "3 two-way streets: lane in both directions 1, one direction only 1, none 1; "
        "1 one-way edges"
    )


# -------------------------------------------------------------------- report
def test_report_lists_problems():
    df = pd.DataFrame(
        {"edge_id": ["1-2-0", "1-2-0"], "length_m": [5.0, 5.0], "has_dedicated_lane": [True, True]}
    )
    report = build_quality_report([profile_dataset(df, "edges")], title="Test")
    assert report.startswith("# Test")
    assert "| No duplicate edge_id | FAIL |" in report
    assert "`edges`: No duplicate edge_id" in report


# ------------------------------------------------------------------ fixtures
def test_fixture_tables_pass(sample_stations, sample_population, sample_edges):
    for df, name in [
        (sample_stations, "stations"),
        (sample_population, "population"),
        (sample_edges, "edges"),
    ]:
        assert _failed(profile_dataset(df, name, validate_schema=True)) == set(), name


# -------------------------------------------------------------- traceability
@pytest.fixture
def fixture_inputs(tmp_path, fixtures_dir):
    # An empty processed directory forces the fallback to the committed fixtures.
    return load_traceability_inputs(tmp_path / "processed", fixtures_dir)


def _with_tables(inputs, **tables):
    return replace(inputs, tables={**inputs.tables, **tables})


def _consistent_candidates(inputs):
    """Station candidates rebuilt with the stations module from the fixture inputs.

    The committed station-candidate fixture holds hand-typed values, so a report without
    mismatches needs a table produced by the team's own functions.
    """
    t = inputs.tables
    stored = t["station_candidates"]
    lane = compute_lane_connectivity(sorted(stored["cell_id"].unique()), t["edges"], t["stations"])
    frames = []
    for scenario in ("lane_aware", "population_only"):
        pool = stored.loc[stored["scenario"] == scenario, ["cell_id"]].merge(
            t["population"], on="cell_id"
        )
        pool["lane_connectivity"] = pool["cell_id"].map(lane)
        frames.append(select_proposed_stations(pool, scenario))
    return pd.concat(frames, ignore_index=True)


def _gap_owners(report):
    return {g["owner"] for g in report["gaps"]}


def test_loader_falls_back_to_fixtures(fixture_inputs, fixtures_dir):
    assert fixture_inputs.from_fixtures
    assert fixture_inputs.source == fixtures_dir.as_posix()
    assert fixture_inputs.missing_in_processed == TRACEABILITY_REQUIRED_TABLES
    assert all(fixture_inputs.tables[name] is not None for name in TRACEABILITY_TABLES)
    markdown = generate_traceability_report(fixture_inputs)["markdown"]
    assert SYNTHETIC_LABEL in markdown.split("## Summary")[0]


def test_loader_uses_processed_data_when_complete(tmp_path, fixtures_dir):
    processed = tmp_path / "processed"
    processed.mkdir()
    for name in TRACEABILITY_REQUIRED_TABLES:
        shutil.copy(fixtures_dir / f"sample_{name}.parquet", processed / f"{name}.parquet")
    inputs = load_traceability_inputs(processed, fixtures_dir)
    assert not inputs.from_fixtures
    assert inputs.source == processed.as_posix()
    assert inputs.tables["routes"] is None  # optional tables are not taken from fixtures
    report = generate_traceability_report(inputs)
    assert SYNTHETIC_LABEL not in report["markdown"]
    assert _gap_owners(report) == {"src/bubi/routing", "src/bubi/ingestion", "src/bubi/population"}


def test_full_fixture_run_has_no_mismatches(fixture_inputs):
    inputs = _with_tables(fixture_inputs, station_candidates=_consistent_candidates(fixture_inputs))
    report = generate_traceability_report(inputs)

    assert report["mismatches"] == []
    assert report["gaps"] == []
    assert len(report["corridors"]) == 15
    assert len(report["stations"]) == 4  # lane_aware 1 cell, population_only 3
    rows = report["corridors"] + report["corridor_edges"] + report["stations"]
    assert {row["status"] for row in rows} == {"match"}

    # Worked fixture example of the design doc, section 15.1.
    edge = next(r for r in report["corridor_edges"] if r["edge_id"] == "n2-n1-0")
    assert edge["volume_recomputed"] == pytest.approx(41.56346531644629)
    assert edge["gap_length_m"] == 450
    assert edge["continuity_factor_recomputed"] == pytest.approx(1.125)
    assert edge["score_recomputed"] == pytest.approx(21041.504316450937)
    assert {r["robustness_recomputed"] for r in report["corridors"]} == {"robust"}


def test_committed_station_fixture_matches_stations_module(fixture_inputs):
    report = generate_traceability_report(fixture_inputs)
    assert report["mismatches"] == []
    assert {row["status"] for row in report["stations"]} == {"match"}


def test_injected_mismatch_is_flagged(fixture_inputs):
    edge_scores = fixture_inputs.tables["edge_scores"].copy()
    edge_scores.loc[edge_scores["edge_id"] == "n1-n5-0", "volume"] = 999.0
    corridors = fixture_inputs.tables["corridors"].copy()
    corridors.loc[corridors["corridor_id"] == "corr_bl_02", "score"] = 1.0
    inputs = _with_tables(
        fixture_inputs,
        edge_scores=edge_scores,
        corridors=corridors,
        station_candidates=_consistent_candidates(fixture_inputs),
    )
    report = generate_traceability_report(inputs)

    flagged = {(m["table"], m["scenario"], m["item"], m["field"]) for m in report["mismatches"]}
    assert ("corridors", "baseline", "corr_bl_02", "score") in flagged
    assert ("edge_scores", "baseline", "n1-n5-0", "volume") in flagged
    # The changed volume no longer explains the stored score, so the implied factor differs.
    assert ("edge_scores", "baseline", "n1-n5-0", "continuity_factor") in flagged
    assert "**MISMATCH**: score" in report["markdown"]


@pytest.mark.parametrize("missing", TRACEABILITY_TABLES)
def test_missing_table_is_a_gap_with_owner(fixture_inputs, missing):
    inputs = _with_tables(fixture_inputs, **{missing: None})
    report = generate_traceability_report(inputs)  # must not raise
    gap = next(g for g in report["gaps"] if g["missing"] == f"`{missing}` table")
    assert gap["owner"] == TABLE_OWNERS[missing]
    assert f"`{TABLE_OWNERS[missing]}`" in report["markdown"].split("## Gaps")[1]


def test_missing_routes_leaves_corridor_values_unchecked(fixture_inputs):
    report = generate_traceability_report(_with_tables(fixture_inputs, routes=None))
    assert {row["status"] for row in report["corridors"]} == {NOT_CHECKED}
    assert all(row["volume_recomputed"] is None for row in report["corridor_edges"])
    assert "n/a" in report["markdown"]


def test_missing_stations_and_population_leave_station_values_unchecked(fixture_inputs):
    no_stations = generate_traceability_report(_with_tables(fixture_inputs, stations=None))
    lane_aware = [r for r in no_stations["stations"] if r["scenario"] == "lane_aware"]
    assert all(r["lane_connectivity_recomputed"] is None for r in lane_aware)
    assert all("lane_connectivity" in r["unchecked_fields"] for r in lane_aware)

    no_population = generate_traceability_report(_with_tables(fixture_inputs, population=None))
    assert all(r["population_recomputed"] is None for r in no_population["stations"])
    assert all(r["score_recomputed"] is None for r in no_population["stations"])


def test_fewer_than_three_scenarios_is_a_scenarios_gap(fixture_inputs):
    t = fixture_inputs.tables
    keep = {
        name: t[name][t[name]["scenario"] != "population_only"]
        for name in ("edge_scores", "corridors", "routes")
    }
    report = generate_traceability_report(_with_tables(fixture_inputs, **keep))
    scenario_gaps = [g for g in report["gaps"] if g["owner"] == "src/bubi/scenarios"]
    assert len(scenario_gaps) == 2  # stored and recomputed tables
    assert all("population_only" in g["missing"] for g in scenario_gaps)
    assert all(row["robustness_stored"] is None for row in report["corridors"])


@pytest.mark.parametrize(
    ("table", "column", "bad_value"),
    [
        ("edge_scores", "score", -1.0),
        ("corridors", "rank", 0),
        ("station_candidates", "scenario", "baseline"),
    ],
)
def test_malformed_input_raises_schema_error(fixture_inputs, table, column, bad_value):
    df = fixture_inputs.tables[table].copy()
    df.loc[df.index[0], column] = bad_value
    with pytest.raises(pandera.errors.SchemaError):
        generate_traceability_report(_with_tables(fixture_inputs, **{table: df}))


def test_report_is_deterministic(fixture_inputs):
    first = generate_traceability_report(fixture_inputs)["markdown"]
    assert generate_traceability_report(fixture_inputs)["markdown"] == first
    shuffled = {
        name: df.sample(frac=1.0, random_state=7)
        for name, df in fixture_inputs.tables.items()
        if name != "edges"
    }
    assert generate_traceability_report(_with_tables(fixture_inputs, **shuffled))["markdown"] == (
        first
    )


def test_mismatch_status_names_the_fields(fixture_inputs):
    candidates = _consistent_candidates(fixture_inputs).copy()
    index = candidates.index[
        (candidates["scenario"] == "lane_aware") & (candidates["cell_id"] == "891e037aa0bffff")
    ][0]
    candidates.loc[index, "lane_connectivity"] = 1.0
    report = generate_traceability_report(
        _with_tables(fixture_inputs, station_candidates=candidates)
    )
    row = next(
        r
        for r in report["stations"]
        if r["scenario"] == "lane_aware" and r["cell_id"] == "891e037aa0bffff"
    )
    assert row["status"] == MISMATCH
    assert "lane_connectivity" in row["mismatched_fields"]
