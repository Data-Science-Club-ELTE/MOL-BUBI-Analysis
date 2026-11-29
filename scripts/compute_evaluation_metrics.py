#!/usr/bin/env python3
"""Compute the metrics of docs/evaluation_metrics.md on the fixture run (issue #75).

From the repository root, after `make install`:

    .venv/Scripts/python.exe scripts/compute_evaluation_metrics.py   # Windows
    .venv/bin/python scripts/compute_evaluation_metrics.py           # macOS / Linux

It prints the Markdown tables that docs/evaluation_report.md carries. A test checks that
the report holds this exact output, so after any data change rerun it and paste the
result into the report. Every table is validated against its contract schema on load.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import h3
import pandas as pd
import yaml

from bubi.contracts.io import load_contract_table
from bubi.dashboard.data import as_id_list
from bubi.profiling.catchment import nearest_station_distance_m
from bubi.routing.router import build_graph, route_station_pairs
from bubi.scenarios.runner import (
    DEFAULT_TOP_K,
    SCENARIOS,
    build_scenario_comparison_view,
    scenario_run_params_from_config,
)
from bubi.stations.selector import filter_candidate_cells, select_proposed_stations

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = REPO_ROOT / "tests" / "fixtures"
DEFAULT_CONFIG = REPO_ROOT / "config" / "default_config.yaml"
TABLES = (
    "stations",
    "population",
    "edges",
    "station_candidates",
    "routes",
    "edge_scores",
    "corridors",
    "trip_matrix",
)
EXPANSION = SCENARIOS[1:]  # the scenarios with proposed stations

# Metrics the specification itself defers (docs/evaluation_metrics.md section 4).
DEFERRED = [
    (
        "M4",
        "Network walking distance vs straight-line buffer",
        "No walking network is built; straight-line distance (D15) is used instead.",
    ),
    (
        "M8",
        "Gap share of trips",
        "Deferred in the specification without an exact formula; computing it here "
        "would invent a definition.",
    ),
    (
        "M9",
        "Corridor continuity index (city level)",
        "Only the edge-level continuity factor is defined (design doc section 15); the "
        "city-level metric is deferred until processed edges and routed volumes exist.",
    ),
    (
        "M15, M16",
        "Parameter sensitivity across a grid",
        "Defined as an offline analysis for the methodology appendix, not a pipeline metric.",
    ),
    (
        "M13/M14 seeds",
        "Top-k overlap across random seeds",
        "The demand model is deterministic and ignores the seed (D16), so the overlap is "
        "1.0 by construction; there is nothing to measure.",
    ),
]


def load_tables(data_dir: Path) -> dict[str, pd.DataFrame]:
    """Every table the metrics read, validated against its contract schema.

    Fixtures are named ``sample_<table>.parquet``; pipeline outputs ``<table>.parquet``.
    """
    prefix = "sample_" if (data_dir / "sample_stations.parquet").exists() else ""
    return {t: load_contract_table(t, data_dir / f"{prefix}{t}.parquet") for t in TABLES}


def proposed_points(candidates: pd.DataFrame, scenario: str) -> pd.DataFrame:
    """Selected candidates of one scenario, in rank order, as points at their H3 cell centres."""
    chosen = candidates[(candidates["scenario"] == scenario) & candidates["rank"].notna()]
    chosen = chosen.sort_values("rank")
    centres = [h3.cell_to_latlng(cell) for cell in chosen["cell_id"]]
    return pd.DataFrame(
        {
            "cell_id": chosen["cell_id"].tolist(),
            "lat": [lat for lat, _ in centres],
            "lon": [lon for _, lon in centres],
        }
    )


def coverage_by_scenario(
    population: pd.DataFrame,
    stations: pd.DataFrame,
    candidates: pd.DataFrame,
    walk_m: float,
) -> pd.DataFrame:
    """One row per population cell: covered by an existing station, and newly served (M1).

    ``new_<scenario>`` is true when the cell centre is more than ``walk_m`` from every
    existing station and within ``walk_m`` of a proposed one. Each cell is one row, so a
    cell near two proposed stations is counted once.
    """
    out = population[["cell_id", "population"]].reset_index(drop=True)
    out["existing"] = nearest_station_distance_m(out["cell_id"], stations) <= walk_m
    for scenario in EXPANSION:
        proposed = proposed_points(candidates, scenario)
        near_new = nearest_station_distance_m(out["cell_id"], proposed) <= walk_m
        out[f"new_{scenario}"] = near_new & ~out["existing"]
    return out


def top_k_corridor_edges(corridors: pd.DataFrame, scenario: str, top_k: int) -> set[str]:
    """E(s, k): the directed edges of the top-k corridors of one scenario."""
    top = corridors[(corridors["scenario"] == scenario) & (corridors["rank"] <= top_k)]
    return {edge_id for value in top["edge_ids"] for edge_id in as_id_list(value)}


def jaccard(first: set[str], second: set[str]) -> float:
    union = first | second
    return len(first & second) / len(union) if union else float("nan")


def _routing_report(tables: dict[str, pd.DataFrame], scenario: str) -> dict[str, Any] | None:
    """M12 for one scenario, or None when the trip matrix has no rows for it."""
    trips = tables["trip_matrix"][tables["trip_matrix"]["scenario"] == scenario]
    if trips.empty:
        return None
    edges = tables["edges"]
    _, report = route_station_pairs(build_graph(edges), trips, tables["stations"], edges=edges)
    return report


def reselected_population_only(
    tables: dict[str, pd.DataFrame], config: dict[str, Any]
) -> dict[str, Any]:
    """M1 for ``population_only`` when the stations module picks the stations itself.

    The ``station_candidates`` fixture is typed by hand and does not match what the
    stations module selects (PR #98). The technical report (#74) re-selects this way, so
    the cross-check needs the same number. ``lane_aware`` is left out: it needs lane
    connectivity, which the technical report does not recompute either.
    """
    params = scenario_run_params_from_config(config)
    walk_m = float(params["walk_coverage_threshold_m"])
    pool = filter_candidate_cells(
        tables["population"],
        tables["stations"],
        walk_m,
        float(config["demand"]["population_threshold_per_cell"]),
    )
    picked = select_proposed_stations(
        pool, "population_only", int(params["candidate_n"]), float(params["min_spacing_m"])
    )
    picked["scenario"] = "population_only"
    coverage = coverage_by_scenario(tables["population"], tables["stations"], picked, walk_m)
    chosen = picked[picked["rank"].notna()].sort_values("rank")
    return {
        "cells": chosen["cell_id"].tolist(),
        "newly_served": float(coverage.loc[coverage["new_population_only"], "population"].sum()),
    }


def compute_metrics(
    tables: dict[str, pd.DataFrame], config: dict[str, Any], top_k: int = DEFAULT_TOP_K
) -> dict[str, Any]:
    """Every computable metric of docs/evaluation_metrics.md, per scenario and across them.

    Raises:
        ValueError: if a top-k corridor uses an edge that is not in the edges table.
    """
    params = scenario_run_params_from_config(config)
    walk_m = float(params["walk_coverage_threshold_m"])
    candidate_n = int(params["candidate_n"])
    k_scaling = float(config["demand"]["gravity_scaling_k"])

    candidates = tables["station_candidates"]
    coverage = coverage_by_scenario(tables["population"], tables["stations"], candidates, walk_m)
    total_population = float(coverage["population"].sum())
    length_m = tables["edges"].set_index("edge_id")["length_m"]
    scores = tables["edge_scores"]
    routes_total = tables["routes"].groupby("scenario")["trip_count"].sum()
    matrix_total = tables["trip_matrix"].groupby("scenario")["trip_count"].sum()

    top_edges = {s: top_k_corridor_edges(tables["corridors"], s, top_k) for s in SCENARIOS}
    per_scenario: dict[str, dict[str, Any]] = {}
    for scenario in SCENARIOS:
        expansion = scenario != "baseline"
        new_mask = coverage[f"new_{scenario}"] if expansion else False
        newly_served = float(coverage.loc[new_mask, "population"].sum()) if expansion else 0.0
        served = float(coverage.loc[coverage["existing"] | new_mask, "population"].sum())

        edges = top_edges[scenario]
        unknown = sorted(edges - set(length_m.index))
        if unknown:
            raise ValueError(f"top-{top_k} corridors of {scenario} use unknown edges {unknown}")
        corridor_m = float(length_m[sorted(edges)].sum())
        in_top = (scores["scenario"] == scenario) & scores["edge_id"].isin(edges)
        volume = float(scores.loc[in_top, "volume"].sum())

        trips = float(routes_total.get(scenario, 0.0))
        added = trips - float(routes_total.get("baseline", 0.0))
        proposed_cells = proposed_points(candidates, scenario)["cell_id"].tolist()
        n_proposed = len(proposed_cells)
        per_scenario[scenario] = {
            "newly_served": newly_served,
            "served_share": served / total_population,
            "proposed_cells": proposed_cells,
            "n_proposed": n_proposed,
            "corridor_m": corridor_m,
            "top_k_volume": volume,
            "volume_per_km": volume / (corridor_m / 1000) if corridor_m else None,
            "trips_matrix": float(matrix_total[scenario]) if scenario in matrix_total else None,
            "trips_routes": trips,
            "added_trips": added,
            "routing": _routing_report(tables, scenario),
        }
        if expansion:
            per_scenario[scenario].update(
                {
                    "per_station_config": newly_served / candidate_n,
                    "per_station_actual": newly_served / n_proposed if n_proposed else None,
                    "per_km": newly_served / (corridor_m / 1000) if corridor_m else None,
                    "d10_added_trips": k_scaling * newly_served,
                }
            )

    view = build_scenario_comparison_view(scores, tables["corridors"], top_k=top_k)
    all_three = set.intersection(*top_edges.values())
    any_one = set.union(*top_edges.values())
    return {
        "params": {
            "walk_m": walk_m,
            "candidate_n": candidate_n,
            "top_k": top_k,
            "k_scaling": k_scaling,
        },
        "rows": {name: len(table) for name, table in tables.items()},
        "total_population": total_population,
        "scenarios": per_scenario,
        "jaccard": {
            (a, b): jaccard(top_edges[a], top_edges[b])
            for i, a in enumerate(SCENARIOS)
            for b in SCENARIOS[i + 1 :]
        },
        "robust_share": len(all_three) / len(any_one) if any_one else float("nan"),
        "labels": view.groupby(["level", "label"]).size().to_dict(),
        "reselected": reselected_population_only(tables, config),
    }


# ---------------------------------------------------------------- formatting


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(row) + " |" for row in rows]


def _num(value: float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{value:,.{digits}f}"


def format_report(result: dict[str, Any]) -> str:
    """The Markdown tables for docs/evaluation_report.md, ASCII only."""
    p, sc = result["params"], result["scenarios"]
    k, n = p["top_k"], p["candidate_n"]
    na = "n/a (baseline)"
    blocked = "not computable, see below"

    def each(fn) -> list[str]:
        return [fn(sc[s]) if s != "baseline" else na for s in SCENARIOS]

    def routing(m: dict[str, Any]) -> str:
        r = m["routing"]
        if r is None:
            return blocked
        return (
            f"{r['unroutable_pairs']} of {r['total_pairs']} pairs; "
            f"{r['dropped_trips']:,.2f} of {r['total_trips']:,.2f} trips dropped"
        )

    lines = ["#### Inputs and parameters", ""]
    lines += _table(
        ["Item", "Value"],
        [[f"`{name}` rows", str(count)] for name, count in result["rows"].items()]
        + [
            ["Total population in the fixture", f"{result['total_population']:,.0f}"],
            ["Walk coverage distance (m)", f"{p['walk_m']:,.0f}"],
            ["N proposed stations (config)", str(n)],
            ["Top-k cut-off", str(k)],
            ["Gravity scaling k (D10)", f"{p['k_scaling']}"],
        ],
    )

    lines += ["", "#### Results per metric", ""]
    lines += _table(
        ["ID", "Metric (unit)", *SCENARIOS],
        [
            [
                "M1",
                "Newly served population (persons)",
                *[f"{sc[s]['newly_served']:,.0f}" for s in SCENARIOS],
            ],
            [
                "M2",
                "Share of fixture population within walk distance (%)",
                *[f"{sc[s]['served_share']:.1%}" for s in SCENARIOS],
            ],
            [
                "M3",
                f"Newly served per new station, M1 / N with N = {n} (persons)",
                *each(lambda m: _num(m["per_station_config"], 1)),
            ],
            [
                "M3",
                "Newly served per new station, M1 / stations actually proposed (persons)",
                *each(lambda m: f"{_num(m['per_station_actual'], 1)} (M1 / {m['n_proposed']})"),
            ],
            [
                "M5",
                f"Top-{k} corridor length (km)",
                *[f"{sc[s]['corridor_m'] / 1000:,.2f}" for s in SCENARIOS],
            ],
            [
                "M6",
                "Newly served population per km of top-k corridor (persons/km)",
                *each(lambda m: _num(m["per_km"])),
            ],
            [
                "M7",
                "Route volume on top-k edges per km of top-k corridor (trips/km)",
                *[_num(sc[s]["volume_per_km"]) for s in SCENARIOS],
            ],
            [
                "M10",
                "Total synthetic trips in `trip_matrix` (trips)",
                *[
                    _num(sc[s]["trips_matrix"]) if sc[s]["trips_matrix"] is not None else blocked
                    for s in SCENARIOS
                ],
            ],
            [
                "M11",
                "Demand per newly served person, formula as specified (trips/person); "
                "not meaningful on fixtures",
                *each(lambda m: _num(m["added_trips"] / m["newly_served"], 3)),
            ],
            [
                "M12",
                "Unroutable station pairs and dropped trips",
                *[routing(sc[s]) for s in SCENARIOS],
            ],
        ],
    )

    lines += ["", "#### Absolute and per newly served person (design doc section 7.3)", ""]
    header = ["Measure"]
    for s in EXPANSION:
        header += [f"{s} absolute", f"{s} per newly served person"]

    def pair(key: str, digits: int = 2) -> list[str]:
        cells = []
        for s in EXPANSION:
            value, people = sc[s][key], sc[s]["newly_served"]
            cells += [_num(value, digits), _num(value / people if people else None, 3)]
        return cells

    lines += _table(
        header,
        [
            [
                "Added synthetic trips vs baseline, `routes` formula (trips), M11; "
                "not meaningful on fixtures",
                *pair("added_trips"),
            ],
            [
                "Side note: trips in the scenario's `routes` rows, read as added trips (trips)",
                *pair("trips_routes"),
            ],
            [
                f"D10 expectation: added trips = {p['k_scaling']} x M1 (trips)",
                *pair("d10_added_trips"),
            ],
            [f"Top-{k} corridor length (m)", *pair("corridor_m", 0)],
            [f"Route volume on top-{k} corridor edges (trips)", *pair("top_k_volume")],
        ],
    )

    lines += ["", f"#### Top-{k} overlap and robustness (M13, M14)", ""]
    lines += _table(
        ["Comparison", f"Value (top-{k} corridor edges)"],
        [[f"Jaccard, {a} vs {b}", f"{v:.2f}"] for (a, b), v in result["jaccard"].items()]
        + [["Robust corridor share (in the top-k of all three)", f"{result['robust_share']:.2f}"]],
    )
    lines += ["", "Labels from `build_scenario_comparison_view` (W5-2, issue #73):", ""]
    lines += _table(
        ["Level", "Label", "Items"],
        [[level, label, str(count)] for (level, label), count in result["labels"].items()],
    )

    fixture_po, module_po = sc["population_only"], result["reselected"]
    lines += ["", "#### Cross-check: population_only re-selected by the stations module", ""]
    lines += _table(
        ["Station set", "Stations", "Cells (rank order)", "M1 (persons)"],
        [
            [
                "`station_candidates` fixture (used above)",
                str(fixture_po["n_proposed"]),
                ", ".join(f"`{c}`" for c in fixture_po["proposed_cells"]),
                f"{fixture_po['newly_served']:,.0f}",
            ],
            [
                "`select_proposed_stations` on the fixture population",
                str(len(module_po["cells"])),
                ", ".join(f"`{c}`" for c in module_po["cells"]),
                f"{module_po['newly_served']:,.0f}",
            ],
        ],
    )

    lines += ["", "#### Not computable on the fixture run", ""]
    lines += _table(
        ["ID", "Metric", "Reason"],
        [
            [
                "M10",
                f"Total synthetic trips for {', '.join(EXPANSION)}",
                "The `trip_matrix` fixture has rows for `baseline` only; the scenario "
                "runner (#61) that would produce the others is a stub.",
            ],
            [
                "M12",
                f"Unroutable pairs for {', '.join(EXPANSION)}",
                "No trip matrix rows and no station rows for the proposed stations exist "
                "until the scenario runner (#61) is implemented.",
            ],
        ]
        + [[mid, name, reason] for mid, name, reason in DEFERRED],
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K)
    args = parser.parse_args(argv)

    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    result = compute_metrics(load_tables(args.data_dir), config, args.top_k)
    print(format_report(result), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
