#!/usr/bin/env python3
"""Run the MOL Bubi pipeline stage by stage, validating every table it writes.

Stages run in dependency order. Each stage either:
- DONE: ran, validated its output through ``bubi.contracts.io`` and wrote it (or found
  the existing file identical and left it untouched);
- EXISTING: the pipeline does not build it (its module is not implemented yet, or a
  separate script builds it), but a valid output file is already on disk, so later
  stages can use it;
- BLOCKED: it cannot run yet (owning issue named), its separately built output is not
  on disk, or an input comes from a blocked stage;
- FAILED: an input is missing or invalid, or the stage raised; the run stops here;
- NOT_RUN: a previous stage failed.

Outputs are written to a temporary file and renamed into place only after validation,
so a failed stage never leaves a half-written table behind.

  python scripts/run_pipeline.py                      # same as `make run-pipeline`
  python scripts/run_pipeline.py --report-json report.json
  python scripts/run_pipeline.py --stage trips        # one stage, inputs read from disk
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import yaml
from pandera.errors import SchemaError, SchemaErrors

from bubi.contracts.io import SCHEMA_REGISTRY, load_contract_table, save_contract_table
from bubi.corridors import (
    calculate_edge_route_volumes,
    detect_gaps_and_score_edges,
    merge_edges_into_corridors,
)
from bubi.demand import generate_synthetic_trips
from bubi.ingestion import ingest_futar_stations
from bubi.ingestion.futar_snapshot import IngestionError
from bubi.population.grid import aggregate_population_to_h3
from bubi.routing.performance import default_workers
from bubi.scenarios import build_scenario_comparison_view, run_all_scenarios
from bubi.stations import build_station_candidates

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path("config/default_config.yaml")
PROCESSED = "data/processed"
SCENARIO_OUTPUT_DIR = PROCESSED
SCENARIO_COMPARISON = f"{PROCESSED}/scenario_comparison.parquet"
SCENARIO_TABLES = ("trip_matrix", "routes", "edge_scores", "corridors")

DONE, EXISTING, BLOCKED, FAILED, NOT_RUN = "DONE", "EXISTING", "BLOCKED", "FAILED", "NOT_RUN"
# Errors a stage can raise on bad or missing data. Anything else is a bug and propagates.
STAGE_ERRORS = (OSError, ValueError, SchemaError, SchemaErrors, IngestionError)

Runner = Callable[[list[Path], dict], pd.DataFrame | dict[str, pd.DataFrame]]
# Called as progress(position, total, stage_name) before a stage runs; position is 1-based.
Progress = Callable[[int, int, str], None]


@dataclass(frozen=True)
class StageOutput:
    path: str  # relative to the repository root
    # Contract table name in bubi.contracts.io.SCHEMA_REGISTRY, or None for a derived
    # table that has no contract yet.
    schema: str | None


@dataclass(frozen=True)
class Stage:
    name: str
    inputs: tuple[str, ...]  # paths relative to the repository root
    output: str
    # Contract table name in bubi.contracts.io.SCHEMA_REGISTRY, or None for a derived
    # table that has no contract yet.
    schema: str | None
    run: Runner | None = None
    blocked_by: str | None = None  # owning issue while the stage cannot run
    reason: str = "module not implemented yet"  # why it cannot run, shown with blocked_by
    built_by: str | None = None  # script that builds the output outside the pipeline
    # Validate only these schema columns, for intermediate tables that hold part of a
    # contract table (edge volumes are the first three columns of edge_scores).
    columns: tuple[str, ...] | None = None
    # Further files the same stage writes. The runner returns a mapping keyed by these
    # paths when a stage produces more than its primary output.
    extra_outputs: tuple[StageOutput, ...] = ()


@dataclass
class StageResult:
    stage: str
    status: str
    output: str
    detail: str = ""
    changed: bool = False


def _run_stations(inputs: list[Path], config: dict) -> pd.DataFrame:
    (raw_path,) = inputs
    expected = config["stations"]["snapshot_sha256"]
    actual = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    if actual != expected:
        raise ValueError(
            f"{raw_path} has SHA-256 {actual}, but config stations.snapshot_sha256 is {expected}"
        )
    return ingest_futar_stations(raw_path=raw_path)


def _run_population(inputs: list[Path], config: dict) -> pd.DataFrame:
    (raster_path,) = inputs
    return aggregate_population_to_h3(
        raster_path,
        h3_resolution=config["spatial"]["h3_resolution"],
        bbox=tuple(config["spatial"]["study_area_bbox"]),
    )


def _run_candidates(inputs: list[Path], config: dict) -> pd.DataFrame:
    stations_path, population_path, edges_path = inputs
    scoring = config["station_scoring"]
    return build_station_candidates(
        load_contract_table("population", population_path),
        load_contract_table("stations", stations_path),
        load_contract_table("edges", edges_path),
        min_population=config["demand"]["population_threshold_per_cell"],
        walk_coverage_threshold_m=scoring["walk_coverage_threshold_m"],
        reach_m=scoring["R"],
        n_stations=scoring["candidate_n"],
        min_spacing_m=scoring["min_spacing_m"],
    )


def _run_trips(inputs: list[Path], config: dict) -> pd.DataFrame:
    stations_path, population_path = inputs
    # Baseline only; the scenario stage builds the two expansion station sets.
    return generate_synthetic_trips(
        load_contract_table("stations", stations_path),
        load_contract_table("population", population_path),
        scenario="baseline",
        k_scaling=config["demand"]["gravity_scaling_k"],
        beta_decay=config["demand"]["gravity_beta"],
        random_seed=config["project"]["random_seed"],
        walk_threshold_m=config["station_scoring"]["walk_coverage_threshold_m"],
    )


def _run_volumes(inputs: list[Path], config: dict) -> pd.DataFrame:
    (routes_path,) = inputs
    return calculate_edge_route_volumes(load_contract_table("routes", routes_path))


def _run_scores(inputs: list[Path], config: dict) -> pd.DataFrame:
    edges_path, volumes_path = inputs
    return detect_gaps_and_score_edges(
        load_contract_table("edges", edges_path),
        load_contract_table("edge_scores", volumes_path, validate=False),
    )


def _run_corridors(inputs: list[Path], config: dict) -> pd.DataFrame:
    edges_path, scores_path = inputs
    return merge_edges_into_corridors(
        load_contract_table("edges", edges_path),
        load_contract_table("edge_scores", scores_path),
    )


def _run_scenarios(inputs: list[Path], config: dict) -> dict[str, pd.DataFrame]:
    stations_path, candidates_path, population_path, edges_path = inputs
    tables = run_all_scenarios(
        config,
        stations=load_contract_table("stations", stations_path),
        station_candidates=load_contract_table("station_candidates", candidates_path),
        population=load_contract_table("population", population_path),
        edges=load_contract_table("edges", edges_path),
        workers=default_workers(),
    )
    outputs = {_scenario_output(name): tables[name] for name in SCENARIO_TABLES}
    outputs[SCENARIO_COMPARISON] = build_scenario_comparison_view(
        tables["edge_scores"], tables["corridors"]
    )
    return outputs


def _scenario_output(table: str) -> str:
    return f"{SCENARIO_OUTPUT_DIR}/{table}.parquet"


def build_stages(config: dict) -> list[Stage]:
    """Declare every stage in dependency order."""
    raw_dir = config["paths"]["data_raw_dir"]
    stations = f"{PROCESSED}/stations.parquet"
    population = f"{PROCESSED}/population.parquet"
    edges = f"{PROCESSED}/edges.parquet"
    trips = f"{PROCESSED}/trip_matrix.parquet"
    routes = f"{PROCESSED}/routes.parquet"
    volumes = f"{PROCESSED}/edge_volumes.parquet"
    scores = f"{PROCESSED}/edge_scores.parquet"
    candidates = f"{PROCESSED}/station_candidates.parquet"
    corridors = f"{PROCESSED}/corridors.parquet"
    # The network build needs osmium and the raw PBF, so it stays a separate script (#15).
    return [
        Stage(
            "stations",
            (f"{raw_dir}/{config['stations']['snapshot_file']}",),
            stations,
            "stations",
            run=_run_stations,
        ),
        Stage(
            "population",
            (f"{raw_dir}/{config['demand']['population_raster_file']}",),
            population,
            "population",
            run=_run_population,
        ),
        Stage("edges", (), edges, "edges", built_by="scripts/build_network.py"),
        Stage(
            "candidates",
            (stations, population, edges),
            candidates,
            "station_candidates",
            run=_run_candidates,
        ),
        Stage("trips", (stations, population), trips, "trip_matrix", run=_run_trips),
        # Routing 126k pairs takes hours (#77), so the route build is its own
        # command and the pipeline only validates and consumes its output.
        Stage(
            "routes",
            (trips, edges, stations),
            routes,
            "routes",
            built_by="scripts/build_routes.py",
        ),
        Stage(
            "volumes",
            (routes,),
            volumes,
            "edge_scores",
            run=_run_volumes,
            columns=("scenario", "edge_id", "volume"),
        ),
        Stage("scores", (edges, volumes), scores, "edge_scores", run=_run_scores),
        Stage(
            "corridors",
            (edges, scores),
            corridors,
            "corridors",
            run=_run_corridors,
        ),
        # The runner owns the scenario tables and its declared layout: four combined
        # contract tables under outputs/scenarios, plus the derived comparison view.
        Stage(
            "scenarios",
            (stations, candidates, population, edges),
            SCENARIO_COMPARISON,
            None,
            run=_run_scenarios,
            extra_outputs=tuple(
                StageOutput(_scenario_output(name), name) for name in SCENARIO_TABLES
            ),
        ),
    ]


def run_pipeline(
    root: Path,
    config: dict,
    only: str | None = None,
    progress: Progress | None = None,
) -> list[StageResult]:
    """Run every stage under ``root`` and return one result per stage.

    With ``only``, run just that stage on the inputs already on disk and return its result.
    Earlier stages are not run, but a missing input that a blocked stage would produce is
    still reported as BLOCKED with the owning issue, exactly as in a full run.

    ``progress`` is called before each stage the run reaches, so a long pipeline can show
    which stage is running. Stages skipped by ``only`` or by an earlier failure are not
    reported.
    """
    stages = build_stages(config)
    if only is not None and only not in {stage.name for stage in stages}:
        names = ", ".join(stage.name for stage in stages)
        raise ValueError(f"unknown stage {only!r}; stages are: {names}")
    producer = {stage.output: stage for stage in stages}
    unavailable: set[str] = set()  # outputs of blocked stages that are not on disk
    results: list[StageResult] = []
    failed = False
    total = 1 if only is not None else len(stages)
    position = 0

    for stage in stages:
        output = root / stage.output
        if only is not None and stage.name != only:
            # Skipped, but its output counts as unavailable if a full run would block it.
            waits = stage.run is None or any(path in unavailable for path in stage.inputs)
            if waits and not output.exists():
                unavailable.add(stage.output)
            continue
        if failed:
            results.append(StageResult(stage.name, NOT_RUN, stage.output))
            continue

        position += 1
        if progress is not None:
            progress(position, total, stage.name)

        if stage.run is None:
            result = _use_existing_output(stage, output)
            if result.status == BLOCKED:
                unavailable.add(stage.output)
            failed = result.status == FAILED
            results.append(result)
            continue

        blocked_inputs = [path for path in stage.inputs if path in unavailable]
        if blocked_inputs:
            upstream = ", ".join(
                _blocked_label(producer[path], producer, unavailable) for path in blocked_inputs
            )
            results.append(StageResult(stage.name, BLOCKED, stage.output, f"upstream: {upstream}"))
            unavailable.add(stage.output)
            continue

        missing = [path for path in stage.inputs if not (root / path).exists()]
        if missing:
            detail = f"stage '{stage.name}' is missing input {', '.join(missing)}"
            results.append(StageResult(stage.name, FAILED, stage.output, detail))
            failed = True
            continue

        try:
            produced = stage.run([root / path for path in stage.inputs], config)
            tables = produced if isinstance(produced, dict) else {stage.output: produced}
            declared = [(stage.output, stage.schema)] + [
                (extra.path, extra.schema) for extra in stage.extra_outputs
            ]
            if set(tables) != {path for path, _ in declared}:
                raise ValueError(f"stage '{stage.name}' returned outputs {sorted(tables)}")
            # Validate the whole bundle before writing any file, so a bad table does not
            # leave half of a multi-table stage on disk.
            validated = {
                path: _validate(schema, tables[path], stage.columns) for path, schema in declared
            }
            changed = False
            for path, schema in declared:
                changed |= _write_if_changed(schema, stage.columns, validated[path], root / path)
        except STAGE_ERRORS as exc:
            detail = f"stage '{stage.name}' failed: {type(exc).__name__}: {exc}"
            results.append(StageResult(stage.name, FAILED, stage.output, detail))
            failed = True
            continue
        detail = _done_detail(validated, changed)
        results.append(StageResult(stage.name, DONE, stage.output, detail, changed))

    return results


def _blocked_label(stage: Stage, producer: dict[str, Stage], unavailable: set[str]) -> str:
    """Name a blocked stage and, through its blocked inputs, the issue it waits on."""
    if stage.blocked_by or stage.built_by:
        return f"{stage.name} ({stage.blocked_by or stage.built_by})"
    upstream = ", ".join(
        _blocked_label(producer[path], producer, unavailable)
        for path in stage.inputs
        if path in unavailable
    )
    return f"{stage.name} (via {upstream})"


def _done_detail(validated: dict[str, pd.DataFrame], changed: bool) -> str:
    state = "written" if changed else "unchanged"
    if len(validated) == 1:
        (df,) = validated.values()
        return f"{len(df)} rows, {state}"
    counts = ", ".join(f"{Path(path).stem} {len(df)} rows" for path, df in validated.items())
    return f"{counts}; {state}"


def _use_existing_output(stage: Stage, output: Path) -> StageResult:
    """Handle a stage the pipeline does not build itself."""
    if not output.exists() or stage.schema is None:
        if stage.built_by:
            detail = f"not on disk; build it with {stage.built_by}"
        else:
            detail = f"{stage.reason}, owned by {stage.blocked_by}"
        return StageResult(stage.name, BLOCKED, stage.output, detail)
    try:
        df = _validate(stage.schema, _read(stage.schema, output), stage.columns)
    except STAGE_ERRORS as exc:
        detail = f"existing {stage.output} is invalid: {type(exc).__name__}: {exc}"
        return StageResult(stage.name, FAILED, stage.output, detail)
    source = f"built by {stage.built_by}" if stage.built_by else f"blocked by {stage.blocked_by}"
    detail = f"{source}; using existing file ({len(df)} rows)"
    return StageResult(stage.name, EXISTING, stage.output, detail)


def _read(schema: str | None, path: Path) -> pd.DataFrame:
    if schema is None:
        return pd.read_parquet(path)
    return load_contract_table(schema, path, validate=False)


def _validate(
    schema: str | None, df: pd.DataFrame, columns: tuple[str, ...] | None = None
) -> pd.DataFrame:
    if schema is None:
        return df
    contract = SCHEMA_REGISTRY[schema]
    if columns is not None:
        contract = contract.select_columns(list(columns))
    return contract.validate(df)


def _write_if_changed(
    schema: str | None, columns: tuple[str, ...] | None, df: pd.DataFrame, output: Path
) -> bool:
    """Write ``df`` atomically unless ``output`` already holds the same table."""
    if _same_as_existing(schema, columns, df, output):
        return False
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f".{output.name}.", dir=output.parent) as scratch:
        tmp = Path(scratch) / output.name
        if schema is None:
            df.to_parquet(tmp, index=False, compression="zstd", compression_level=9)
        else:
            save_contract_table(
                df,
                schema,
                tmp,
                validate=False,
                compression="zstd",
                compression_level=9,
            )
        os.replace(tmp, output)
    return True


def _same_as_existing(
    schema: str | None, columns: tuple[str, ...] | None, df: pd.DataFrame, output: Path
) -> bool:
    if not output.exists():
        return False
    try:
        existing = _validate(schema, _read(schema, output), columns)
    except STAGE_ERRORS:
        return False  # an invalid old file is replaced by the new, validated table
    return _comparable(existing).equals(_comparable(df))


def _comparable(df: pd.DataFrame) -> pd.DataFrame:
    """``df`` with list-like cells as tuples, so a table compares equal after a round trip.

    Parquet stores list cells (``corridors.edge_ids``, ``routes.edges``) as lists but reads
    them back as NumPy arrays, which never compare equal to the lists just computed.
    """
    list_like = (list, tuple, np.ndarray)
    out = df.reset_index(drop=True)
    for column in out.columns:
        if pd.api.types.is_object_dtype(out[column]):
            out[column] = out[column].map(lambda v: tuple(v) if isinstance(v, list_like) else v)
    return out


def format_report(results: list[StageResult]) -> str:
    width = max(len(result.stage) for result in results)
    lines = [f"{r.stage:<{width}}  {r.status:<8}  {r.output}  {r.detail}" for r in results]
    return "\n".join(lines)


def _show_progress(position: int, total: int, stage: str) -> None:
    print(f"[{position}/{total}] {stage} ...", file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    parser.add_argument("--config", type=Path, help="default: <root>/config/default_config.yaml")
    parser.add_argument("--report-json", type=Path, help="also write the results as JSON")
    parser.add_argument(
        "--stage", help="run only this stage, reading its inputs from disk (e.g. trips)"
    )
    args = parser.parse_args(argv)

    config_path = args.config or args.root / DEFAULT_CONFIG
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    try:
        results = run_pipeline(args.root, config, only=args.stage, progress=_show_progress)
    except ValueError as exc:
        parser.error(str(exc))

    print(format_report(results))
    if args.report_json:
        args.report_json.parent.mkdir(parents=True, exist_ok=True)
        payload = [asdict(result) for result in results]
        args.report_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return 1 if any(result.status == FAILED for result in results) else 0


if __name__ == "__main__":
    sys.exit(main())
