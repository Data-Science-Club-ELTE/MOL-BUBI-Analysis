"""Scenario comparison state shared by every difference view on the dashboard.

The dashboard needs the same robust/station-dependent labels, newly served population
and per-person metrics in the map, the comparison panel and the corridor table. Building
them separately would let the views disagree, and a control that updates only one of them
would leave a stale layer on screen. build_scenario_summary reads the loaded tables once
and returns one ScenarioSummary; switching scenario only selects a key from that object.

All functions here return data. The Streamlit layer in bubi.dashboard.app does the
drawing and printing.

Metric IDs follow docs/specs/evaluation_metrics.md: M1 newly served population, M6 newly
served people per km of new corridor, M11 demand per newly served person, M13 share of
top-k edges that are robust.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import h3
import pandas as pd

from bubi.dashboard.data import (
    SCENARIOS,
    DashboardData,
    as_id_list,
    for_scenario,
    proposed_stations,
)
from bubi.profiling.catchment import nearest_station_distance_m
from bubi.scenarios.runner import (
    DEFAULT_TOP_K,
    LABEL_ROBUST,
    LABEL_STATION_DEPENDENT,
    build_scenario_comparison_view,
)

DEFAULT_WALK_COVERAGE_M = 350.0

EMPTY_CELLS = pd.DataFrame(columns=["cell_id", "population"])


@dataclass
class ScenarioSummary:
    """One rebuilt comparison state: labels, metrics and difference layers per scenario."""

    top_k: int
    walk_coverage_m: float
    comparison_view: pd.DataFrame = field(default_factory=pd.DataFrame)
    corridor_labels: dict[tuple[str, str], str] = field(default_factory=dict)
    edge_labels: dict[str, str] = field(default_factory=dict)
    metrics: pd.DataFrame = field(default_factory=pd.DataFrame)
    newly_served: dict[str, pd.DataFrame] = field(default_factory=dict)
    new_corridors: dict[str, pd.DataFrame] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _cell_centres(cell_ids: pd.Series) -> pd.DataFrame:
    """H3 cell centres as a lat/lon frame, skipping ids that are not valid cells."""
    rows = []
    for cell_id in cell_ids:
        try:
            centre = h3.cell_to_latlng(str(cell_id))
        except (ValueError, TypeError, h3.H3BaseException):
            continue
        rows.append({"lat": centre[0], "lon": centre[1]})
    return pd.DataFrame(rows, columns=["lat", "lon"])


def newly_served_population_cells(
    population: pd.DataFrame | None,
    stations: pd.DataFrame | None,
    proposed: pd.DataFrame | None,
    walk_coverage_m: float = DEFAULT_WALK_COVERAGE_M,
) -> pd.DataFrame:
    """Population cells within walk_coverage_m of a proposed station and no existing one.

    Distances are straight-line from cell centre to station in EPSG:23700, the same
    lower-bound measure as the catchment analysis (design decision D15). Returns
    cell_id and population columns; an empty frame when nothing is newly served.
    """
    if population is None or population.empty or proposed is None or proposed.empty:
        return EMPTY_CELLS.copy()

    cells = population[["cell_id", "population"]].copy()
    cells["cell_id"] = cells["cell_id"].astype(str)
    proposed_points = _cell_centres(proposed["cell_id"])
    if proposed_points.empty:
        return EMPTY_CELLS.copy()

    dist_proposed = nearest_station_distance_m(cells["cell_id"], proposed_points)
    if stations is None or stations.empty:
        dist_existing = pd.Series(float("inf"), index=cells.index)
    else:
        dist_existing = nearest_station_distance_m(cells["cell_id"], stations)

    served = (dist_proposed <= walk_coverage_m) & (dist_existing > walk_coverage_m)
    return cells.loc[served].reset_index(drop=True)


def corridors_absent_from_baseline(
    corridors: pd.DataFrame | None,
    scenario: str,
    top_k: int = DEFAULT_TOP_K,
) -> pd.DataFrame:
    """Top-k corridors of scenario whose edges are not all in the baseline top-k.

    Corridor IDs restart in every scenario, so corridors are compared by directed edge
    IDs, never by corridor_id. A corridor counts as present in both scenarios when
    every one of its edges is in the baseline top-k.
    """
    if corridors is None or corridors.empty:
        return pd.DataFrame(columns=["scenario", "corridor_id", "edge_ids", "score", "rank"])
    if scenario == "baseline":
        return corridors.iloc[0:0]

    scenario_top = for_scenario(corridors, scenario).sort_values("rank").head(top_k)
    if scenario_top.empty:
        return scenario_top

    baseline_top = for_scenario(corridors, "baseline").sort_values("rank").head(top_k)
    baseline_edges: set[str] = set()
    for value in baseline_top.get("edge_ids", []):
        baseline_edges.update(as_id_list(value))

    is_new = [
        not set(as_id_list(row["edge_ids"])).issubset(baseline_edges)
        for _, row in scenario_top.iterrows()
    ]
    return scenario_top.loc[is_new]


def _edge_labels(corridors: pd.DataFrame | None, top_k: int) -> dict[str, str]:
    """Fallback edge labels from corridor top-k sets when edge_scores is unavailable."""
    if corridors is None or corridors.empty:
        return {}
    top_sets = {scenario: _top_edges(None, corridors, scenario, top_k) for scenario in SCENARIOS}
    labels = {}
    for edge in set().union(*top_sets.values()):
        present = sum(edge in top_sets[scenario] for scenario in SCENARIOS)
        labels[edge] = LABEL_ROBUST if present == len(SCENARIOS) else LABEL_STATION_DEPENDENT
    return labels


def _corridor_labels(
    corridors: pd.DataFrame | None,
    comparison_view: pd.DataFrame,
    edge_labels: dict[str, str],
) -> dict[tuple[str, str], str]:
    """Label every corridor row of every scenario by its matched corridor group.

    The comparison view groups corridors across scenarios when they share a directed
    edge. A corridor with no match in the view gets the label of its edges, or
    station-dependent when that is also unknown.
    """
    if corridors is None or corridors.empty:
        return {}

    groups = (
        comparison_view[comparison_view["level"] == "corridor"]
        if not comparison_view.empty
        else comparison_view
    )
    group_edges = [
        (str(row["label"]), set(as_id_list(row["edge_ids"]))) for _, row in groups.iterrows()
    ]

    labels: dict[tuple[str, str], str] = {}
    for scenario in SCENARIOS:
        for _, corridor in for_scenario(corridors, scenario).iterrows():
            corridor_edges = set(as_id_list(corridor["edge_ids"]))
            matched = next(
                (label for label, edges in group_edges if corridor_edges & edges),
                None,
            )
            if matched is None:
                own = [edge_labels.get(edge, LABEL_STATION_DEPENDENT) for edge in corridor_edges]
                matched = (
                    LABEL_ROBUST
                    if own and all(label == LABEL_ROBUST for label in own)
                    else LABEL_STATION_DEPENDENT
                )
            labels[(scenario, str(corridor["corridor_id"]))] = matched
    return labels


def _corridor_km(edges: pd.DataFrame | None, corridors: pd.DataFrame) -> float:
    """Kilometres of corridor edges that still have no dedicated lane."""
    if edges is None or edges.empty or corridors.empty:
        return 0.0
    corridor_edges = {edge for value in corridors["edge_ids"] for edge in as_id_list(value)}
    selected = edges[edges["edge_id"].isin(corridor_edges)]
    return float(selected.loc[~selected["has_dedicated_lane"], "length_m"].sum()) / 1000.0


def _top_edges(
    edge_scores: pd.DataFrame | None,
    corridors: pd.DataFrame | None,
    scenario: str,
    top_k: int,
) -> set[str]:
    if edge_scores is not None and not edge_scores.empty:
        rows = for_scenario(edge_scores, scenario)
        return set(rows.loc[rows["rank"] <= top_k, "edge_id"].astype(str))
    if corridors is not None and not corridors.empty:
        rows = for_scenario(corridors, scenario).sort_values("rank").head(top_k)
        return {edge for value in rows["edge_ids"] for edge in as_id_list(value)}
    return set()


def build_scenario_summary(
    data: DashboardData,
    top_k: int = DEFAULT_TOP_K,
    walk_coverage_m: float = DEFAULT_WALK_COVERAGE_M,
) -> ScenarioSummary:
    """Build the comparison state for all three scenarios from one set of loaded tables.

    The comparison view is optional: when edge_scores or corridors is missing the
    dashboard still gets metrics from the tables it does have, and notes says what could
    not be classified.
    """
    edges = data.get("edges")
    edge_scores = data.get("edge_scores")
    corridors = data.get("corridors")
    notes: list[str] = []

    comparison_view = pd.DataFrame()
    if (
        edge_scores is not None
        and not edge_scores.empty
        and corridors is not None
        and not corridors.empty
    ):
        try:
            comparison_view = build_scenario_comparison_view(edge_scores, corridors, top_k=top_k)
        except ValueError as err:
            notes.append(f"Scenario comparison view could not be built: {err}")

    if not comparison_view.empty:
        edge_rows = comparison_view[comparison_view["level"] == "edge"]
        edge_labels = dict(zip(edge_rows["item_id"].astype(str), edge_rows["label"].astype(str)))
    else:
        edge_labels = _edge_labels(corridors, top_k)
    corridor_labels = _corridor_labels(corridors, comparison_view, edge_labels)

    routes = data.get("routes")
    baseline_routes = for_scenario(routes, "baseline")
    baseline_trips = (
        float(baseline_routes["trip_count"].sum()) if not baseline_routes.empty else 0.0
    )

    newly_served: dict[str, pd.DataFrame] = {}
    new_corridors: dict[str, pd.DataFrame] = {}
    rows = []
    for scenario in SCENARIOS:
        proposed = proposed_stations(data, scenario)
        scenario_corridors = for_scenario(corridors, scenario)
        top_corridors = (
            scenario_corridors.sort_values("rank").head(top_k)
            if not scenario_corridors.empty
            else scenario_corridors
        )
        scenario_routes = for_scenario(routes, scenario)
        trips = float(scenario_routes["trip_count"].sum()) if not scenario_routes.empty else 0.0
        corridor_km = _corridor_km(edges, top_corridors)

        new_corridors[scenario] = corridors_absent_from_baseline(corridors, scenario, top_k)

        if scenario == "baseline":
            newly_cells = EMPTY_CELLS.copy()
            m1 = 0.0
            m6: float | None = None
            m11: float | None = None
            m13: float | None = None
        else:
            newly_cells = newly_served_population_cells(
                data.get("population"),
                data.get("stations"),
                proposed,
                walk_coverage_m=walk_coverage_m,
            )
            m1 = float(newly_cells["population"].sum()) if not newly_cells.empty else 0.0
            m6 = m1 / corridor_km if m1 > 0 and corridor_km > 0 else None
            m11 = (trips - baseline_trips) / m1 if m1 > 0 and not scenario_routes.empty else None
            top = _top_edges(edge_scores, corridors, scenario, top_k)
            m13 = (
                round(sum(edge_labels.get(edge) == LABEL_ROBUST for edge in top) / len(top), 3)
                if top and edge_labels
                else None
            )

        newly_served[scenario] = newly_cells
        rows.append(
            {
                "scenario": scenario,
                "proposed stations": len(proposed),
                "corridors": len(scenario_corridors),
                "new corridors vs baseline": len(new_corridors[scenario]),
                "corridor km": round(corridor_km, 2),
                "synthetic trips": trips,
                "newly served people (M1)": m1,
                "demand per newly served person (M11)": m11,
                "newly served per corridor km (M6)": m6,
                "robust top-k edge share (M13)": m13,
            }
        )

    return ScenarioSummary(
        top_k=top_k,
        walk_coverage_m=walk_coverage_m,
        comparison_view=comparison_view,
        corridor_labels=corridor_labels,
        edge_labels=edge_labels,
        metrics=pd.DataFrame(rows),
        newly_served=newly_served,
        new_corridors=new_corridors,
        notes=notes,
    )
