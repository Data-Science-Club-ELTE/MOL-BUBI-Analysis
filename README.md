# MOL Bubi Bike-Lane & Station Recommendation Tool

An interactive, data-driven decision support tool recommending prioritized bike-lane corridors and expansion stations in Budapest based on network connectivity, topography, and population demand.

---

## 1. Quick Start

### Prerequisites
- Python >= 3.10
- [`uv`](https://docs.astral.sh/uv/) installed on your machine.

### Installation & Environment Setup
```bash
# Clone the repository
git clone <repo-url>
cd scaffold

# Create virtual environment and install all dependencies in editable mode
make install
# or directly:
uv venv .venv
uv pip install -e ".[dev]"

# Generate mock data fixtures (Budapest Belváros sample)
make fixtures

# Run contract tests to verify environment
make test

# Launch the interactive Streamlit dashboard
make dashboard
```

---

## 2. Team Architecture & Module Ownership

Modules are designed to be **completely independent**. Each module has its own `README.md` with input/output contracts and sample fixtures under `tests/fixtures/`. You do **not** need to wait for upstream pipelines to write and test your logic.

| Module | Subpackage | Owner | Core Deliverable |
|---|---|---|---|
| **Station Ingestion** | `src/bubi/ingestion/` | CS 1 | BKK Futár station snapshot + real GPS route conversion |
| **Network & Lanes** | `src/bubi/network/` | Geoinformatics MSc | OSMnx street/walk graphs, per-direction lane tags, slope integration |
| **Population** | `src/bubi/population/` | CS 5 & Geoinformatics MSc | WorldPop/GHSL raster to H3 res-9 grid aggregation |
| **Demand Generator** | `src/bubi/demand/` | Data Science MSc | Gravity-style trip generation $P_i \times P_j \times f(d_{ij})$ |
| **Routing Engine** | `src/bubi/routing/` | CS 2 | Slope-aware routing with bridge/tunnel slope interpolation |
| **Corridor Scoring** | `src/bubi/corridors/` | CS 3 & Data Science MSc | Per-direction gap detection, volume aggregation, corridor ranking |
| **Station Scoring** | `src/bubi/stations/` | CS 5 & Data Science MSc | Station candidate filtering, lane connectivity, product scoring |
| **Scenario Runner** | `src/bubi/scenarios/` | CS 5 & Data Science MSc | Tri-scenario execution (`baseline`, `lane_aware`, `population_only`) |
| **Dashboard** | `src/bubi/dashboard/` | CS 4 & BA / Data Analysis | Streamlit + Folium interactive map & scenario comparison |
| **Data Profiling** | `src/bubi/profiling/` | BA / Data Science & BA / DA | Profiling reports, data dictionary, traceability check |

---

## 3. Data Contracts

All data passing between modules is strictly validated using [Pandera](https://pandera.readthedocs.io/) schemas defined in `src/bubi/contracts/schemas.py`:

1. `stations`: `station_id`, `name`, `lat`, `lon`
2. `population`: `cell_id` (H3 res 9), `population`
3. `edges`: `edge_id` (`u-v-key`), `osm_way_id`, `length_m`, `has_dedicated_lane`, `is_bridge`, `is_tunnel`, `grade`, `geometry` (LineString)
4. `station_candidates`: `scenario`, `cell_id`, `population`, `lane_connectivity`, `score`, `rank`
5. `routes`: `scenario`, `start_station_id`, `end_station_id`, `route_type`, `edges`, `trip_count`
6. `edge_scores`: `scenario`, `edge_id`, `volume`, `score`, `rank`
7. `corridors`: `scenario`, `corridor_id`, `edge_ids`, `score`, `rank`

---

## 4. How to Work in Isolation

1. Check your assigned module's `README.md` (e.g. `src/bubi/routing/README.md`).
2. Load mock fixtures from `tests/fixtures/` using `bubi.contracts.io.load_contract_table`.
3. Implement your core function inside the module stub.
4. Validate your outputs against the contract schema:
   ```python
   from bubi.contracts.schemas import RoutesSchema

   RoutesSchema.validate(df_result)
   ```
5. Run your module test:
   ```bash
   pytest tests/test_modules_mock.py
   ```
6. Format and lint before submitting a PR:
   ```bash
   make lint
   ```

---

## 5. Running the Pipeline

`make run-pipeline` rebuilds the processed tables in `data/processed/` from the raw inputs in `data/raw/`. Every table is validated against its contract schema before the next stage reads it.

### Prerequisite

The `stations` stage reads the frozen Futár snapshot named in `config/default_config.yaml` (`stations.snapshot_file`). `data/raw/` is git-ignored, so restore the file first as described in `docs/reference/ingestion_notes.md` §10.2. Without it the run stops at `stations` with `FAILED`.

### Stage order

| # | Stage | Output | Reads |
|---|---|---|---|
| 1 | `stations` | `stations.parquet` | raw Futár snapshot |
| 2 | `population` | `population.parquet` | raw population raster |
| 3 | `edges` | `edges.parquet` | `scripts/build_network.py` |
| 4 | `candidates` | `station_candidates.parquet` | stations, population, edges |
| 5 | `trips` | `trip_matrix.parquet` | stations, population |
| 6 | `routes` | `routes.parquet` | trip_matrix, edges |
| 7 | `volumes` | `edge_volumes.parquet` | routes |
| 8 | `scores` | `edge_scores.parquet` | edges, edge_volumes |
| 9 | `corridors` | `corridors.parquet` | edges, edge_scores |
| 10 | `scenarios` | `data/processed/{trip_matrix,routes,edge_scores,corridors}.parquet` and `scenario_comparison.parquet` | stations, station_candidates, population, edges |

The `scenarios` stage calls `run_all_scenarios` and writes the four combined contract tables to `data/processed/`, one file per table with rows for all three scenarios. It also writes the derived comparison view to `data/processed/scenario_comparison.parquet`. The comparison is not one of the seven contract tables, so the stage validates the four contract tables and writes the view without a contract schema. The earlier `trips` stage still builds the `baseline` scenario only; the scenario stage rebuilds demand, routes, scores and corridors for all three station sets from the same configuration.

A stage whose module is not implemented yet does not fail the run. It reports `BLOCKED` with the issue that owns it, and stages that need its output report `BLOCKED` with that issue too. If a valid output file is already on disk, the stage reports `EXISTING` and later stages use the file. The full list of statuses is in `docs/reference/ingestion_notes.md` §10.4.

### Environment variables

None. The pipeline reads only the saved snapshot and makes no API requests. `BKK_FUTAR_API_KEY` is needed only to fetch a **new** Futár snapshot (`docs/reference/ingestion_notes.md` §10.3).

### Commands

```bash
# Run every stage
make run-pipeline

# Run one stage, reading its inputs from data/processed/
make run-pipeline PIPELINE_ARGS="--stage trips"

# Also write the results as JSON
make run-pipeline PIPELINE_ARGS="--report-json pipeline_report.json"

# Rebuild from a clean clone and compare with the committed tables
python scripts/check_reproducibility.py
```

With `--stage`, earlier stages are not run. An input that a blocked stage would produce is still reported as `BLOCKED` with the owning issue. An input missing for any other reason makes the stage `FAILED`, and the detail names the file. `scripts/run_pipeline.py` exits with 1 if any stage fails and with 2 for an unknown stage name; `make` then reports the recipe as failed.
