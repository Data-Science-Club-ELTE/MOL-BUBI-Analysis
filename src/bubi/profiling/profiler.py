"""Data profiling, quality checks, and requirements traceability matrix."""

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd

from bubi.contracts.io import load_contract_table, validate_table
from bubi.corridors.scoring import (
    calculate_continuity_factors,
    calculate_edge_route_volumes,
    detect_gaps_and_score_edges,
    merge_edges_into_corridors,
)
from bubi.scenarios.runner import DEFAULT_TOP_K, SCENARIOS, build_scenario_comparison_view
from bubi.stations.selector import compute_lane_connectivity, select_proposed_stations

# Same box as `spatial.study_area_bbox` in config/default_config.yaml:
# (min_lon, min_lat, max_lon, max_lat).
BUDAPEST_BBOX: tuple[float, float, float, float] = (18.92, 47.35, 19.33, 47.61)
H3_RESOLUTION = 9

# Check outcomes used in every check result.
PASS = "pass"
FAIL = "fail"
INFO = "info"
UNRESOLVED = "unresolved"


def profile_dataset(
    df: pd.DataFrame,
    dataset_name: str,
    *,
    bbox: tuple[float, float, float, float] = BUDAPEST_BBOX,
    reference_count: Optional[int] = None,
    reference_total: Optional[float] = None,
    total_tolerance: float = 0.10,
    validate_schema: bool = False,
) -> dict[str, Any]:
    """Generate summary data quality metrics and table-specific quality checks.

    Args:
        df: Table to profile.
        dataset_name: Contract table name ("stations", "population", "edges", ...).
        bbox: Study-area box (min_lon, min_lat, max_lon, max_lat) for station coordinates.
        reference_count: Station count reported by the source (Futár), if known.
        reference_total: Official population total for the study area, if known.
        total_tolerance: Allowed relative difference between our total and reference_total.
        validate_schema: Also validate the table against its Pandera contract schema.

    Returns:
        Summary dict with "dataset", "rows", "columns", "null_counts" and "checks".
        Each check is a dict with "check", "status" (pass/fail/info/unresolved) and "detail".
    """
    checks: list[dict[str, str]] = []
    if validate_schema:
        checks.append(_check_schema(df, dataset_name))

    if dataset_name == "stations":
        checks += _check_stations(df, bbox, reference_count)
    elif dataset_name == "population":
        checks += _check_population(df, reference_total, total_tolerance)
    elif dataset_name == "edges":
        checks += _check_edges(df)

    return {
        "dataset": dataset_name,
        "rows": len(df),
        "columns": list(df.columns),
        "null_counts": df.isnull().sum().to_dict(),
        "checks": checks,
    }


def build_quality_report(
    profiles: list[dict[str, Any]],
    title: str = "Data Quality Report",
    notes: Optional[list[str]] = None,
) -> str:
    """Render profile_dataset() results as a Markdown report."""
    lines = [f"# {title}", ""]
    if notes:
        lines += [f"- {note}" for note in notes] + [""]

    problems: list[str] = []
    for profile in profiles:
        name = profile["dataset"]
        nulls = {col: n for col, n in profile["null_counts"].items() if n}
        lines += [
            f"## {name}",
            "",
            f"- Rows: {profile['rows']}",
            f"- Columns: {', '.join(f'`{c}`' for c in profile['columns'])}",
            f"- Missing values: {nulls if nulls else 'none'}",
            "",
            "| Check | Result | Details |",
            "|---|---|---|",
        ]
        for check in profile["checks"]:
            lines.append(f"| {check['check']} | {check['status'].upper()} | {check['detail']} |")
            if check["status"] == FAIL:
                problems.append(f"`{name}`: {check['check']} ({check['detail']})")
        lines.append("")

    lines += ["## Problems to report to table owners", ""]
    lines += [f"- {p}" for p in problems] if problems else ["- None found."]
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- traceability
TRACEABILITY_REQUIRED_TABLES = ("edge_scores", "corridors", "edges", "station_candidates")
TRACEABILITY_OPTIONAL_TABLES = ("routes", "stations", "population")
TRACEABILITY_TABLES = TRACEABILITY_REQUIRED_TABLES + TRACEABILITY_OPTIONAL_TABLES

# Module that produces each table; every gap and mismatch names it so the right person acts.
TABLE_OWNERS = {
    "edge_scores": "src/bubi/corridors",
    "corridors": "src/bubi/corridors",
    "edges": "src/bubi/network",
    "station_candidates": "src/bubi/stations",
    "routes": "src/bubi/routing",
    "stations": "src/bubi/ingestion",
    "population": "src/bubi/population",
}
SCENARIOS_OWNER = "src/bubi/scenarios"

# What cannot be recomputed or checked when a table is missing.
MISSING_TABLE_EFFECTS = {
    "edge_scores": "stored edge volumes, scores and ranks cannot be checked",
    "corridors": "no stored corridors to check",
    "edges": "gap length, all recomputed corridor values and lane connectivity cannot be recomputed",
    "station_candidates": "no stored station candidates to check",
    "routes": "volume, continuity factor and the recomputed corridor scores, ranks and "
    "robustness labels cannot be recomputed",
    "stations": "lane connectivity, and with it lane_aware station scores and ranks, "
    "cannot be recomputed",
    "population": "candidate population, and with it station scores and ranks, "
    "cannot be recomputed",
}

# The schemas only check single-column keys (design doc section 5.2), so composite keys
# are checked here: a duplicate key would make "the stored value" ambiguous.
TABLE_KEYS = {
    "edge_scores": ["scenario", "edge_id"],
    "corridors": ["scenario", "corridor_id"],
    "station_candidates": ["scenario", "cell_id"],
}

SYNTHETIC_LABEL = "synthetic demo data (D5)"
MATCH = "match"
MISMATCH = "mismatch"
NOT_CHECKED = "not checked"
_REL_TOLERANCE = 1e-9

_STORYBOARD_3 = "docs/plans/demo_storyboard.md step 3"
_METRIC_4 = "docs/specs/evaluation_metrics.md metric 4"
# Fields a displayed recommendation must trace back to its inputs:
# (recommendation, field, how it is recomputed, document that requires it).
TRACEABILITY_FIELDS = (
    ("corridor", "volume", "`calculate_edge_route_volumes(routes)`", _STORYBOARD_3),
    (
        "corridor",
        "gap length",
        "`edges.length_m` where `has_dedicated_lane` is False",
        _STORYBOARD_3,
    ),
    ("corridor", "continuity factor", "`calculate_continuity_factors`", _STORYBOARD_3),
    (
        "corridor",
        "score",
        "`detect_gaps_and_score_edges`, `merge_edges_into_corridors`",
        f"{_STORYBOARD_3}; {_METRIC_4}",
    ),
    (
        "corridor",
        "rank",
        "`detect_gaps_and_score_edges`, `merge_edges_into_corridors`",
        f"{_STORYBOARD_3}; {_METRIC_4}",
    ),
    (
        "corridor",
        "robustness label",
        "`build_scenario_comparison_view`",
        f"{_STORYBOARD_3} and step 4; {_METRIC_4}",
    ),
    (
        "station",
        "population",
        "`population.population` of the candidate cell",
        f"{_STORYBOARD_3}; docs/specs/evaluation_metrics.md metric 1",
    ),
    (
        "station",
        "lane connectivity",
        "`compute_lane_connectivity(edges, stations)`",
        _STORYBOARD_3,
    ),
    ("station", "score", "`select_proposed_stations`", _STORYBOARD_3),
    (
        "station",
        "rank",
        "`select_proposed_stations`",
        "docs/specs/evaluation_metrics.md section 1 (selected means `rank` is not null)",
    ),
)


@dataclass(frozen=True)
class TraceabilityInputs:
    """Tables for ``generate_traceability_report`` and where they were read from.

    ``tables`` maps each name in ``TRACEABILITY_TABLES`` to its table, or ``None`` when it
    is missing. ``from_fixtures`` marks synthetic demo data (D5).
    """

    source: str
    from_fixtures: bool
    tables: Mapping[str, Optional[pd.DataFrame]]
    files: Mapping[str, Optional[str]] = field(default_factory=dict)
    missing_in_processed: tuple[str, ...] = ()


def load_traceability_inputs(processed_dir: Path, fixtures_dir: Path) -> TraceabilityInputs:
    """Read the traceability report inputs from one directory.

    ``processed_dir`` (files ``<table>.parquet``) is used when it holds every table in
    ``TRACEABILITY_REQUIRED_TABLES``. Otherwise every table comes from ``fixtures_dir``
    (files ``sample_<table>.parquet``): mixing the two would compare scores built on
    different street graphs. Tables are not validated here; the report does that.
    """
    processed_dir, fixtures_dir = Path(processed_dir), Path(fixtures_dir)
    missing = tuple(
        name
        for name in TRACEABILITY_REQUIRED_TABLES
        if not (processed_dir / f"{name}.parquet").exists()
    )
    directory, pattern = (
        (fixtures_dir, "sample_{}.parquet") if missing else (processed_dir, "{}.parquet")
    )
    tables: dict[str, Optional[pd.DataFrame]] = {}
    files: dict[str, Optional[str]] = {}
    for name in TRACEABILITY_TABLES:
        path = directory / pattern.format(name)
        found = path.exists()
        files[name] = path.as_posix() if found else None
        tables[name] = load_contract_table(name, path, validate=False) if found else None
    return TraceabilityInputs(
        source=directory.as_posix(),
        from_fixtures=bool(missing),
        tables=tables,
        files=files,
        missing_in_processed=missing,
    )


def generate_traceability_report(
    inputs: TraceabilityInputs,
    *,
    top_k: int = DEFAULT_TOP_K,
    n_stations: int = 10,
    min_spacing_m: float = 400.0,
) -> dict[str, Any]:
    """Recompute every top corridor and selected station candidate and compare with storage.

    Corridors: every stored corridor with ``rank <= top_k`` is rebuilt from ``edges`` and
    ``routes`` with ``calculate_edge_route_volumes``, ``detect_gaps_and_score_edges``,
    ``calculate_continuity_factors`` and ``merge_edges_into_corridors``; the robustness
    label comes from ``build_scenario_comparison_view`` on the stored and on the
    recomputed tables. Station candidates: population comes from ``population``, lane
    connectivity from ``compute_lane_connectivity`` and score and rank from
    ``select_proposed_stations`` over the stored candidate pool of the scenario.

    A missing table is reported as a gap with its owning module, never raised.

    Args:
        inputs: Tables and their source, usually from ``load_traceability_inputs``.
        top_k: Highest corridor rank that counts as a top corridor (evaluation metrics §5).
        n_stations: Proposed stations per scenario (``station_scoring.candidate_n``).
        min_spacing_m: Station spacing (``station_scoring.min_spacing_m``).

    Returns:
        Dict with ``corridors`` (one row per top corridor), ``corridor_edges`` (one row per
        edge of those corridors), ``stations`` (one row per candidate selected in the
        stored or the recomputed table), ``mismatches``, ``gaps`` and ``markdown``. Rows are
        dicts holding ``<field>_stored`` and ``<field>_recomputed`` for each compared field
        (``None`` when it cannot be obtained, NaN when there is no value), ``status``
        (``match``, ``mismatch`` or ``not checked``), ``mismatched_fields`` and
        ``unchecked_fields``.

    Raises:
        pandera.errors.SchemaError: if a table breaks its contract schema
            (``EdgeScoresSchema``, ``CorridorsSchema``, ``StationCandidatesSchema`` and the
            schemas of the other input tables).
    """
    gaps: list[dict[str, str]] = []
    tables = _validated_tables(inputs.tables, gaps)
    recomputed = _recompute_corridor_tables(tables["edges"], tables["routes"], gaps)
    labels_stored = _robustness_labels(
        tables["edge_scores"], tables["corridors"], "stored", top_k, gaps
    )
    labels_recomputed = (
        _robustness_labels(
            recomputed["edge_scores"], recomputed["corridors"], "recomputed", top_k, gaps
        )
        if recomputed is not None
        else None
    )
    corridors, corridor_edges = _corridor_rows(
        tables, recomputed, labels_stored, labels_recomputed, top_k
    )
    stations = _station_rows(tables, n_stations, min_spacing_m, gaps)
    report: dict[str, Any] = {
        "corridors": corridors,
        "corridor_edges": corridor_edges,
        "stations": stations,
        "mismatches": _mismatch_list(corridors, corridor_edges, stations),
        "gaps": gaps,
    }
    report["markdown"] = _traceability_markdown(
        report, inputs, top_k=top_k, n_stations=n_stations, min_spacing_m=min_spacing_m
    )
    return report


def _gap(missing: str, effect: str, owner: str) -> dict[str, str]:
    return {"missing": missing, "effect": effect, "owner": owner}


def _validated_tables(
    tables: Mapping[str, Optional[pd.DataFrame]], gaps: list[dict[str, str]]
) -> dict[str, Optional[pd.DataFrame]]:
    out: dict[str, Optional[pd.DataFrame]] = {}
    for name in TRACEABILITY_TABLES:
        df = tables.get(name)
        if df is None:
            gaps.append(_gap(f"`{name}` table", MISSING_TABLE_EFFECTS[name], TABLE_OWNERS[name]))
            out[name] = None
            continue
        df = validate_table(df, name)
        key = TABLE_KEYS.get(name)
        if key and df.duplicated(key).any():
            gaps.append(
                _gap(
                    f"one row per ({', '.join(key)}) in `{name}`",
                    "duplicate rows found; only the first row of each key is checked",
                    TABLE_OWNERS[name],
                )
            )
            df = df.drop_duplicates(key)
        out[name] = df.reset_index(drop=True)
    return out


def _recompute_corridor_tables(
    edges: Optional[pd.DataFrame], routes: Optional[pd.DataFrame], gaps: list[dict[str, str]]
) -> Optional[dict[str, pd.DataFrame]]:
    """Volumes, edge scores (with continuity factor) and corridors rebuilt from the inputs."""
    if edges is None or routes is None:
        return None  # the missing table is already reported as a gap
    try:
        volumes = calculate_edge_route_volumes(routes)
        edge_scores = detect_gaps_and_score_edges(edges, volumes)
        corridors = merge_edges_into_corridors(edges, edge_scores)
    except ValueError as exc:
        gaps.append(
            _gap(
                "`routes` built on the same street graph as `edges`",
                f"corridor values cannot be recomputed ({exc})",
                TABLE_OWNERS["routes"],
            )
        )
        return None
    # The continuity factor is not stored anywhere, so it is recomputed with the same
    # inputs detect_gaps_and_score_edges uses: base score = volume x gap length.
    length = edge_scores["edge_id"].map(dict(zip(edges["edge_id"], edges["length_m"])))
    gap_scores = edge_scores[["scenario", "edge_id"]].assign(
        base_score=edge_scores["volume"] * length
    )
    # Kept apart from edge_scores, which must stay in its strict contract shape.
    continuity = calculate_continuity_factors(gap_scores)
    return {
        "volumes": volumes,
        "edge_scores": edge_scores,
        "continuity": continuity,
        "corridors": corridors,
    }


def _robustness_labels(
    edge_scores: Optional[pd.DataFrame],
    corridors: Optional[pd.DataFrame],
    which: str,
    top_k: int,
    gaps: list[dict[str, str]],
) -> Optional[dict[str, str]]:
    """Corridor robustness label per edge ID, or None when the comparison cannot run."""
    if edge_scores is None or corridors is None:
        return None
    absent = [
        s
        for s in SCENARIOS
        if s not in set(edge_scores["scenario"]) or s not in set(corridors["scenario"])
    ]
    if absent:
        gaps.append(
            _gap(
                f"{which} `edge_scores` and `corridors` rows for {', '.join(absent)}",
                "robustness labels need all three scenarios",
                SCENARIOS_OWNER,
            )
        )
        return None
    view = build_scenario_comparison_view(edge_scores, corridors, top_k=top_k)
    groups = view[view["level"] == "corridor"]
    return {
        edge_id: label
        for edge_ids, label in zip(groups["edge_ids"], groups["label"])
        for edge_id in edge_ids
    }


def _edge_list(value: object) -> list[str]:
    """``corridors.edge_ids`` cell (list, array or JSON array string) as a list of IDs."""
    if isinstance(value, str):
        value = json.loads(value)
    return [str(edge_id) for edge_id in value]


def _by_key(df: Optional[pd.DataFrame], key: list[str]) -> dict[tuple, dict[str, Any]]:
    if df is None:
        return {}
    return {tuple(row[k] for k in key): row for row in df.to_dict("records")}


def _compare(stored: Any, recomputed: Any) -> str:
    if stored is None or recomputed is None:
        return NOT_CHECKED
    if isinstance(stored, str) or isinstance(recomputed, str):
        return MATCH if stored == recomputed else MISMATCH
    if pd.isna(stored) or pd.isna(recomputed):
        return MATCH if pd.isna(stored) and pd.isna(recomputed) else MISMATCH
    same = math.isclose(float(stored), float(recomputed), rel_tol=_REL_TOLERANCE, abs_tol=1e-9)
    return MATCH if same else MISMATCH


def _compared_row(base: dict[str, Any], values: dict[str, tuple[Any, Any]]) -> dict[str, Any]:
    """``base`` plus stored and recomputed value of each field, and the comparison outcome."""
    row = dict(base)
    mismatched, unchecked = [], []
    for name, (stored, recomputed) in values.items():
        row[f"{name}_stored"] = stored
        row[f"{name}_recomputed"] = recomputed
        outcome = _compare(stored, recomputed)
        if outcome == MISMATCH:
            mismatched.append(name)
        elif outcome == NOT_CHECKED:
            unchecked.append(name)
    row["mismatched_fields"] = mismatched
    row["unchecked_fields"] = unchecked
    if mismatched:
        row["status"] = MISMATCH
    elif unchecked:
        row["status"] = NOT_CHECKED
    else:
        row["status"] = MATCH
    return row


def _worst_status(statuses: list[str]) -> str:
    for status in (MISMATCH, NOT_CHECKED):
        if status in statuses:
            return status
    return MATCH


def _corridor_rows(
    tables: Mapping[str, Optional[pd.DataFrame]],
    recomputed: Optional[dict[str, pd.DataFrame]],
    labels_stored: Optional[dict[str, str]],
    labels_recomputed: Optional[dict[str, str]],
    top_k: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    corridors, edge_scores, edges = tables["corridors"], tables["edge_scores"], tables["edges"]
    if corridors is None:
        return [], []

    stored_edges = _by_key(edge_scores, ["scenario", "edge_id"])
    edge_info = (
        {}
        if edges is None
        else dict(zip(edges["edge_id"], zip(edges["length_m"], edges["has_dedicated_lane"])))
    )
    volumes: dict[tuple, dict[str, Any]] = {}
    edges_re: dict[tuple, dict[str, Any]] = {}
    corridors_re: dict[tuple, dict[str, Any]] = {}
    if recomputed is not None:
        volumes = _by_key(recomputed["volumes"], ["scenario", "edge_id"])
        edges_re = _by_key(
            recomputed["edge_scores"].assign(continuity_factor=recomputed["continuity"]),
            ["scenario", "edge_id"],
        )
        corridors_re = {
            (row["scenario"], tuple(row["edge_ids"])): row
            for row in recomputed["corridors"].to_dict("records")
        }

    def stored_value(key: tuple, name: str) -> Any:
        if edge_scores is None:
            return None
        return stored_edges.get(key, {}).get(name, np.nan)

    def recomputed_value(table: dict, key: tuple, name: str, default: Any = np.nan) -> Any:
        if recomputed is None:
            return None
        return table.get(key, {}).get(name, default)

    top = corridors[corridors["rank"] <= top_k].sort_values(
        ["scenario", "rank", "corridor_id"], kind="mergesort"
    )
    corridor_rows, edge_rows = [], []
    for corridor in top.to_dict("records"):
        scenario, edge_ids = corridor["scenario"], _edge_list(corridor["edge_ids"])
        base = {"scenario": scenario, "corridor_id": corridor["corridor_id"]}
        rows_of_corridor = []
        for edge_id in edge_ids:
            key = (scenario, edge_id)
            gap_length: Any = None
            if edges is not None:
                length, has_lane = edge_info.get(edge_id, (np.nan, False))
                gap_length = 0.0 if has_lane else float(length)
            volume_stored = stored_value(key, "volume")
            score_stored = stored_value(key, "score")
            rows_of_corridor.append(
                _compared_row(
                    {**base, "edge_id": edge_id, "gap_length_m": gap_length},
                    {
                        "volume": (
                            volume_stored,
                            # An edge no route uses has volume 0, not "no value".
                            recomputed_value(volumes, key, "volume", default=0.0),
                        ),
                        "continuity_factor": (
                            _implied_continuity(score_stored, volume_stored, gap_length),
                            recomputed_value(edges_re, key, "continuity_factor"),
                        ),
                        "score": (score_stored, recomputed_value(edges_re, key, "score")),
                        "rank": (
                            stored_value(key, "rank"),
                            recomputed_value(edges_re, key, "rank"),
                        ),
                    },
                )
            )
        edge_rows += rows_of_corridor

        gap_lengths = [row["gap_length_m"] for row in rows_of_corridor]
        match_key = (scenario, tuple(edge_ids))
        corridor_rows.append(
            _compared_row(
                {
                    **base,
                    "edge_ids": edge_ids,
                    "gap_length_m": None if None in gap_lengths else float(np.sum(gap_lengths)),
                    "edges_status": _worst_status([row["status"] for row in rows_of_corridor]),
                },
                {
                    "score": (
                        corridor["score"],
                        recomputed_value(corridors_re, match_key, "score"),
                    ),
                    "rank": (corridor["rank"], recomputed_value(corridors_re, match_key, "rank")),
                    "robustness": (
                        _label_for(labels_stored, edge_ids[0]),
                        _label_for(labels_recomputed, edge_ids[0]),
                    ),
                },
            )
        )
    return corridor_rows, edge_rows


def _label_for(labels: Optional[dict[str, str]], edge_id: str) -> Any:
    """Robustness label of the corridor group holding ``edge_id``; None if no labels exist.

    Every edge of a top-k corridor sits in the same comparison group, so its first edge
    identifies the group.
    """
    if labels is None:
        return None
    return labels.get(edge_id, np.nan)


def _implied_continuity(score: Any, volume: Any, gap_length: Any) -> Any:
    """Continuity factor implied by a stored edge score: score / (volume x gap length).

    The contract stores no continuity factor, so this is the only stored-side value
    to compare the recomputed factor with.
    """
    if score is None or volume is None or gap_length is None:
        return None
    if pd.isna(score) or pd.isna(volume) or pd.isna(gap_length) or volume * gap_length == 0:
        return np.nan
    return float(score) / (float(volume) * float(gap_length))


def _station_rows(
    tables: Mapping[str, Optional[pd.DataFrame]],
    n_stations: int,
    min_spacing_m: float,
    gaps: list[dict[str, str]],
) -> list[dict[str, Any]]:
    candidates = tables["station_candidates"]
    if candidates is None:
        return []
    population = tables["population"]
    population_of = (
        None if population is None else dict(zip(population["cell_id"], population["population"]))
    )

    rows = []
    for scenario, pool in candidates.groupby("scenario", sort=True):
        pool = pool.sort_values("cell_id", kind="mergesort")
        recomputed = _recompute_candidates(
            str(scenario),
            pool["cell_id"].tolist(),
            population_of,
            tables["edges"],
            tables["stations"],
            n_stations,
            min_spacing_m,
            gaps,
        )
        for stored in pool.to_dict("records"):
            again = recomputed[stored["cell_id"]]
            if pd.isna(stored["rank"]) and (again["rank"] is None or pd.isna(again["rank"])):
                continue  # selected in neither table
            rows.append(
                _compared_row(
                    {"scenario": scenario, "cell_id": stored["cell_id"]},
                    {name: (stored[name], again[name]) for name in again},
                )
            )

    def order(row: dict[str, Any]) -> tuple:
        ranks = [row["rank_stored"], row["rank_recomputed"]]
        return (
            row["scenario"],
            *[math.inf if r is None or pd.isna(r) else int(r) for r in ranks],
            row["cell_id"],
        )

    return sorted(rows, key=order)


def _recompute_candidates(
    scenario: str,
    cells: list[str],
    population_of: Optional[dict[str, float]],
    edges: Optional[pd.DataFrame],
    stations: Optional[pd.DataFrame],
    n_stations: int,
    min_spacing_m: float,
    gaps: list[dict[str, str]],
) -> dict[str, dict[str, Any]]:
    """Population, lane connectivity, score and rank per candidate cell; None if impossible."""
    fields = ("population", "lane_connectivity", "score", "rank")
    out: dict[str, dict[str, Any]] = {cell: dict.fromkeys(fields) for cell in cells}
    can_score = population_of is not None

    if population_of is not None:
        absent = [cell for cell in cells if cell not in population_of]
        if absent:
            gaps.append(
                _gap(
                    f"`population` rows for {scenario} candidate cell(s) {', '.join(absent[:5])}",
                    f"{scenario} station scores and ranks cannot be recomputed",
                    TABLE_OWNERS["population"],
                )
            )
            can_score = False
        for cell in cells:
            out[cell]["population"] = population_of.get(cell, np.nan)

    if scenario == "population_only":
        for cell in cells:
            out[cell]["lane_connectivity"] = np.nan  # not an input of population_only
    elif edges is not None and stations is not None:
        for cell, metres in compute_lane_connectivity(cells, edges, stations).items():
            out[cell]["lane_connectivity"] = metres
    else:
        can_score = False

    if can_score:
        pool = pd.DataFrame(
            {
                "cell_id": cells,
                "population": [out[cell]["population"] for cell in cells],
                "lane_connectivity": [out[cell]["lane_connectivity"] for cell in cells],
            }
        )
        selected = select_proposed_stations(pool, scenario, n_stations, min_spacing_m)
        for cell, score, rank in zip(selected["cell_id"], selected["score"], selected["rank"]):
            out[cell]["score"] = float(score)
            out[cell]["rank"] = rank
    return out


def _mismatch_list(
    corridors: list[dict[str, Any]],
    corridor_edges: list[dict[str, Any]],
    stations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    out = []
    for table, rows, item in (
        ("corridors", corridors, "corridor_id"),
        ("edge_scores", corridor_edges, "edge_id"),
        ("station_candidates", stations, "cell_id"),
    ):
        for row in rows:
            for name in row["mismatched_fields"]:
                out.append(
                    {
                        "table": table,
                        "scenario": row["scenario"],
                        "item": row[item],
                        "field": name,
                        "stored": row[f"{name}_stored"],
                        "recomputed": row[f"{name}_recomputed"],
                        "owner": SCENARIOS_OWNER if name == "robustness" else TABLE_OWNERS[table],
                    }
                )
    return out


# ------------------------------------------------------------------ traceability markdown
def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, str):
        return value.replace("|", "/")
    if pd.isna(value):
        return "—"
    number = float(value)
    if number.is_integer():
        return f"{int(number):,}"
    return f"{number:,.4f}".rstrip("0").rstrip(".")


_STATUS_LABELS = {MATCH: "OK", MISMATCH: "**MISMATCH**", NOT_CHECKED: "not checked"}


def _status_text(row: dict[str, Any]) -> str:
    fields = {MISMATCH: row["mismatched_fields"], NOT_CHECKED: row["unchecked_fields"]}
    label = _STATUS_LABELS[row["status"]]
    if row["status"] == MATCH:
        return label
    return f"{label}: " + ", ".join(f.replace("_", " ") for f in fields[row["status"]])


def _md_table(header: list[str], rows: list[list[str]]) -> list[str]:
    if not rows:
        return ["None.", ""]
    return [
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
        *("| " + " | ".join(cells) + " |" for cells in rows),
        "",
    ]


def _row_count(df: Optional[pd.DataFrame]) -> str:
    return "n/a" if df is None else f"{len(df):,}"


def _pair(row: dict[str, Any], name: str) -> list[str]:
    return [_fmt(row[f"{name}_stored"]), _fmt(row[f"{name}_recomputed"])]


def _traceability_markdown(
    report: dict[str, Any],
    inputs: TraceabilityInputs,
    *,
    top_k: int,
    n_stations: int,
    min_spacing_m: float,
) -> str:
    corridors, edges, stations = report["corridors"], report["corridor_edges"], report["stations"]
    mismatches, gaps = report["mismatches"], report["gaps"]

    if inputs.from_fixtures:
        source = f"**Data source:** `{inputs.source}`, {SYNTHETIC_LABEL}."
        if inputs.missing_in_processed:
            missing = ", ".join(f"`{name}`" for name in inputs.missing_in_processed)
            source += (
                f" The processed data has no {missing}, so every table comes from the "
                "fixtures. Values here demonstrate the check; they are not results."
            )
    else:
        source = f"**Data source:** `{inputs.source}`."

    lines = [
        "# Traceability Report",
        "",
        "Regenerate this file from the repository root with `make traceability-report`.",
        "Without `make`, run `.venv/bin/python scripts/generate_traceability_report.py`",
        "(Windows: `.venv\\Scripts\\python.exe scripts/generate_traceability_report.py`).",
        "The file is generated; edit `generate_traceability_report` in",
        "`src/bubi/profiling/profiler.py` instead of this file.",
        "",
        source,
        "",
        "This report is the traceability check of `bubi-technical-design.md` section 9.2:",
        "every displayed recommendation must link to its input counts and scoring logic.",
        "Each value below is recomputed from the input tables with the team's scoring",
        "functions and shown next to its stored copy. A value is a mismatch when the two",
        "differ beyond rounding (relative tolerance 1e-9). `n/a` means the value cannot be",
        "obtained (see Gaps); `—` means there is no value, for example an unselected",
        "candidate or lane connectivity in `population_only`, which does not use it.",
        "",
        "## Summary",
        "",
        f"- Top corridors checked: {len(corridors)} (rank 1 to {top_k} in each scenario), "
        f"with {len(edges)} edges.",
        f"- Selected station candidates checked: {len(stations)} "
        f"(N = {n_stations}, spacing {_fmt(min_spacing_m)} m).",
        f"- Mismatches: {len(mismatches)}.",
        f"- Gaps: {len(gaps)}.",
        "",
        "## Inputs",
        "",
        *_md_table(
            ["Table", "File", "Rows", "Owner"],
            [
                [
                    f"`{name}`",
                    f"`{inputs.files[name]}`" if inputs.files.get(name) else "missing",
                    _row_count(inputs.tables.get(name)),
                    f"`{TABLE_OWNERS[name]}`",
                ]
                for name in TRACEABILITY_TABLES
            ],
        ),
        "## Required fields",
        "",
        *_md_table(
            ["Recommendation", "Field", "Recomputed with", "Required by"],
            [list(spec) for spec in TRACEABILITY_FIELDS],
        ),
        "## Top corridors",
        "",
        "Score is the sum of the corridor's edge scores (volume x gap length x continuity",
        f"factor). Robustness is `robust` when the corridor is in the top {top_k} of all three",
        "scenarios and `station_dependent` otherwise. The volume and continuity factor of",
        "each edge are in the edge breakdown below.",
        "",
        *_md_table(
            [
                "Scenario",
                "Corridor",
                "Edges",
                "Gap length (m)",
                "Score stored",
                "Score recomputed",
                "Rank stored",
                "Rank recomputed",
                "Robustness stored",
                "Robustness recomputed",
                "Status",
                "Edge checks",
            ],
            [
                [
                    row["scenario"],
                    f"`{row['corridor_id']}`",
                    ", ".join(f"`{e}`" for e in row["edge_ids"]),
                    _fmt(row["gap_length_m"]),
                    *_pair(row, "score"),
                    *_pair(row, "rank"),
                    *_pair(row, "robustness"),
                    _status_text(row),
                    _STATUS_LABELS[row["edges_status"]],
                ]
                for row in corridors
            ],
        ),
        "### Edge breakdown",
        "",
        "The contract stores no continuity factor, so the stored value is the one implied",
        "by the stored edge score: score / (volume x gap length). Gap length has no stored",
        "copy; it is `edges.length_m` for an edge without a dedicated lane and 0 otherwise.",
        "",
        *_md_table(
            [
                "Scenario",
                "Corridor",
                "Edge",
                "Gap length (m)",
                "Volume stored",
                "Volume recomputed",
                "Continuity stored",
                "Continuity recomputed",
                "Edge score stored",
                "Edge score recomputed",
                "Edge rank stored",
                "Edge rank recomputed",
                "Status",
            ],
            [
                [
                    row["scenario"],
                    f"`{row['corridor_id']}`",
                    f"`{row['edge_id']}`",
                    _fmt(row["gap_length_m"]),
                    *_pair(row, "volume"),
                    *_pair(row, "continuity_factor"),
                    *_pair(row, "score"),
                    *_pair(row, "rank"),
                    _status_text(row),
                ]
                for row in edges
            ],
        ),
        "## Selected station candidates",
        "",
        "Candidates selected (rank not null) in the stored or the recomputed table. Lane",
        "connectivity is metres of connected dedicated lane within 400 m of the cell centre.",
        "Score and rank are recomputed over the stored candidate pool of the scenario.",
        "",
        *_md_table(
            [
                "Scenario",
                "Cell",
                "Population stored",
                "Population recomputed",
                "Lane connectivity stored",
                "Lane connectivity recomputed",
                "Score stored",
                "Score recomputed",
                "Rank stored",
                "Rank recomputed",
                "Status",
            ],
            [
                [
                    row["scenario"],
                    f"`{row['cell_id']}`",
                    *_pair(row, "population"),
                    *_pair(row, "lane_connectivity"),
                    *_pair(row, "score"),
                    *_pair(row, "rank"),
                    _status_text(row),
                ]
                for row in stations
            ],
        ),
        "## Mismatches",
        "",
        *_md_table(
            ["Table", "Scenario", "Item", "Field", "Stored", "Recomputed", "Owner"],
            [
                [
                    f"`{m['table']}`",
                    m["scenario"],
                    f"`{m['item']}`",
                    m["field"].replace("_", " "),
                    _fmt(m["stored"]),
                    _fmt(m["recomputed"]),
                    f"`{m['owner']}`",
                ]
                for m in mismatches
            ],
        ),
        "## Actions for owners",
        "",
        *_owner_actions(mismatches, gaps, inputs),
        "## Gaps",
        "",
        *_md_table(
            ["Missing", "Effect", "Owner"],
            [[g["missing"], _fmt(g["effect"]), f"`{g['owner']}`"] for g in gaps],
        ),
    ]
    return "\n".join(lines).rstrip("\n") + "\n"


def _owner_actions(
    mismatches: list[dict[str, Any]], gaps: list[dict[str, str]], inputs: TraceabilityInputs
) -> list[str]:
    actions = []
    by_owner: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for m in mismatches:
        by_owner.setdefault((m["owner"], m["table"]), []).append(m)
    for (owner, table), items in sorted(by_owner.items()):
        fields = sorted({m["field"].replace("_", " ") for m in items})
        stored_in = f" (`{inputs.files[table]}`)" if inputs.files.get(table) else ""
        actions.append(
            f"- `{owner}`: {len(items)} stored value(s) in `{table}`{stored_in} differ from "
            f"the value recomputed by the team's functions ({', '.join(fields)}). Rebuild the "
            "table with those functions, or correct its inputs, then regenerate this report."
        )
    for owner in sorted({g["owner"] for g in gaps}):
        count = sum(g["owner"] == owner for g in gaps)
        actions.append(f"- `{owner}`: resolve {count} gap(s) listed under Gaps.")
    return (actions or ["None."]) + [""]


# --------------------------------------------------------------------------- helpers
def _result(check: str, status: str, detail: str) -> dict[str, str]:
    return {"check": check, "status": status, "detail": detail}


def _examples(values: pd.Series, limit: int = 5) -> str:
    items = [str(v) for v in values.head(limit)]
    return f" (e.g. {', '.join(items)})" if items else ""


def _check_schema(df: pd.DataFrame, dataset_name: str) -> dict[str, str]:
    from bubi.contracts.io import SCHEMA_REGISTRY, validate_table

    if dataset_name not in SCHEMA_REGISTRY:
        return _result("Contract schema", INFO, f"no schema registered for '{dataset_name}'")
    try:
        validate_table(df, dataset_name)
    except Exception as exc:  # pandera raises SchemaError / SchemaErrors
        message = str(exc).splitlines()[0][:200]
        return _result("Contract schema", FAIL, message.replace("|", "/"))
    return _result("Contract schema", PASS, "valid")


def _check_stations(
    df: pd.DataFrame,
    bbox: tuple[float, float, float, float],
    reference_count: Optional[int],
) -> list[dict[str, str]]:
    min_lon, min_lat, max_lon, max_lat = bbox
    out = []

    outside = ~df["lat"].between(min_lat, max_lat) | ~df["lon"].between(min_lon, max_lon)
    out.append(
        _result(
            "Coordinates inside Budapest bounding box",
            FAIL if outside.any() else PASS,
            f"{int(outside.sum())} of {len(df)} outside {bbox}"
            + _examples(df.loc[outside, "station_id"]),
        )
    )

    dup_ids = df["station_id"].duplicated(keep=False)
    out.append(
        _result(
            "No duplicate station IDs",
            FAIL if dup_ids.any() else PASS,
            f"{int(dup_ids.sum())} rows share an ID"
            + _examples(df.loc[dup_ids, "station_id"].drop_duplicates()),
        )
    )

    # 5 decimal places is about 1 m in Budapest.
    dup_loc = df[["lat", "lon"]].round(5).duplicated(keep=False)
    out.append(
        _result(
            "No duplicate locations (same lat/lon to ~1 m)",
            FAIL if dup_loc.any() else PASS,
            f"{int(dup_loc.sum())} rows share a location"
            + _examples(df.loc[dup_loc, "station_id"]),
        )
    )

    if reference_count is None:
        out.append(
            _result(
                "Station count vs. Futár",
                UNRESOLVED,
                f"ours = {len(df)}; Futár count not provided",
            )
        )
    else:
        diff = len(df) - reference_count
        out.append(
            _result(
                "Station count vs. Futár",
                PASS if diff == 0 else FAIL,
                f"ours = {len(df)}, Futár = {reference_count}, difference = {diff:+d}",
            )
        )
    return out


def _is_h3_cell(cell: Any, resolution: int = H3_RESOLUTION) -> bool:
    import h3

    try:
        return bool(h3.is_valid_cell(str(cell))) and h3.get_resolution(str(cell)) == resolution
    except Exception:
        return False


def _check_population(
    df: pd.DataFrame,
    reference_total: Optional[float],
    tolerance: float,
) -> list[dict[str, str]]:
    out = []

    negative = df["population"] < 0
    out.append(
        _result(
            "No negative population values",
            FAIL if negative.any() else PASS,
            f"{int(negative.sum())} negative cells" + _examples(df.loc[negative, "cell_id"]),
        )
    )

    invalid = ~df["cell_id"].map(_is_h3_cell)
    out.append(
        _result(
            f"Cell IDs are valid H3 resolution {H3_RESOLUTION}",
            FAIL if invalid.any() else PASS,
            f"{int(invalid.sum())} of {len(df)} invalid" + _examples(df.loc[invalid, "cell_id"]),
        )
    )

    total = float(df["population"].sum())
    if reference_total is None:
        out.append(
            _result(
                "Total population vs. official figure",
                UNRESOLVED,
                f"ours = {total:,.0f}; official figure not provided",
            )
        )
    else:
        rel = (total - reference_total) / reference_total
        out.append(
            _result(
                "Total population vs. official figure",
                PASS if abs(rel) <= tolerance else FAIL,
                f"ours = {total:,.0f}, official = {reference_total:,.0f}, "
                f"difference = {rel:+.1%} (allowed ±{tolerance:.0%})",
            )
        )
    return out


def _check_edges(df: pd.DataFrame) -> list[dict[str, str]]:
    out = []

    dup = df["edge_id"].duplicated(keep=False)
    out.append(
        _result(
            "No duplicate edge_id",
            FAIL if dup.any() else PASS,
            f"{int(dup.sum())} rows share an edge_id"
            + _examples(df.loc[dup, "edge_id"].drop_duplicates()),
        )
    )

    bad_length = ~(df["length_m"] > 0)
    out.append(
        _result(
            "No zero or negative lengths",
            FAIL if bad_length.any() else PASS,
            f"{int(bad_length.sum())} edges with length <= 0 or missing"
            + _examples(df.loc[bad_length, "edge_id"]),
        )
    )

    lane = df["has_dedicated_lane"].astype(bool)
    total_length = float(df["length_m"].sum())
    lane_length = float(df.loc[lane, "length_m"].sum())
    length_share = lane_length / total_length if total_length > 0 else 0.0
    out.append(
        _result(
            "Share of directed edges with a dedicated lane",
            INFO,
            f"{int(lane.sum())} of {len(df)} edges ({lane.mean():.1%}); "
            f"{length_share:.1%} of total length",
        )
    )
    out.append(_lane_direction_check(df))
    return out


def _lane_direction_check(df: pd.DataFrame) -> dict[str, str]:
    """Compare both directions of two-way streets (edge_id format `u-v-key`)."""
    name = "Lane per direction on two-way streets"
    parts = df["edge_id"].astype(str).str.split("-", n=2, expand=True)
    if parts.shape[1] != 3 or parts.isnull().any().any():
        return _result(name, UNRESOLVED, "edge_id is not in `u-v-key` format for every row")

    pairs = pd.DataFrame(
        {
            "a": parts[[0, 1]].min(axis=1),
            "b": parts[[0, 1]].max(axis=1),
            "key": parts[2],
            "lane": df["has_dedicated_lane"].astype(bool).to_numpy(),
        }
    )
    grouped = pairs.groupby(["a", "b", "key"])["lane"].agg(["size", "sum"])
    two_way = grouped[grouped["size"] == 2]
    both = int((two_way["sum"] == 2).sum())
    one = int((two_way["sum"] == 1).sum())
    none = int((two_way["sum"] == 0).sum())
    one_way = int((grouped["size"] == 1).sum())
    return _result(
        name,
        INFO,
        f"{len(two_way)} two-way streets: lane in both directions {both}, "
        f"one direction only {one}, none {none}; {one_way} one-way edges",
    )
