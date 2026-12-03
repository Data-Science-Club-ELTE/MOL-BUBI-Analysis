# Module: Scenarios & Comparison (`src/bubi/scenarios`)

**Owner**: CS 5 & Data Science MSc  
**Collaborators**: CS 4 (Dashboard), BA / Data Analysis (Metrics narrative)

---

## 1. Objective

1. **Run 3 Scenarios**:
   - `baseline`: Existing stations only.
   - `lane_aware`: Existing + $N$ proposed stations (sited using $\text{pop} \times \text{lane\_conn}$).
   - `population_only`: Existing + $N$ proposed stations (sited using $\text{pop}$ only).
2. **Parameter Parity**: Ensure identical random seeds, decay parameter $\beta$, candidate $N$, and walk distance across all runs.
3. **Robustness Classification**:
   - Classify top corridors:
     - **Robust**: Appears in top recommendations across all 3 scenarios.
     - **Station-dependent**: High priority only when specific expansion stations are introduced.
4. **Efficiency Metrics**:
   - Total newly served population.
   - Population newly served per km of recommended bike-lane corridor.

---

## 2. Data Contracts

### Inputs

The runner uses `stations.parquet`, `station_candidates.parquet`, `population.parquet`,
and `edges.parquet` from `paths.data_processed_dir` in the configuration. The fixture
command uses the matching `sample_*.parquet` tables in `paths.fixtures_dir`.

The baseline uses the existing station table. Each expansion appends up to
`station_scoring.candidate_n` rows from its own ranked candidates, starting at rank 1.
Candidates with null ranks are skipped. Each proposed station has ID `new:<cell_id>`
and coordinates at the centre of its H3 hexagonal grid cell. The runner checks the
configured minimum spacing between proposed stations and validates each full station
set before generating demand. The three scenarios share the seed, spacing, station
count, walking threshold, gravity parameters, and routing settings in the same config.
Scenario sections accept `description` and `siting_rule` metadata.

### Scenario output layout

`scripts/run_scenarios.py` writes one Parquet file per table to `data/processed/` by
default, replacing the baseline-only tables from the earlier pipeline stages. Each file
contains the rows for all three runs, identified by the `scenario` column.

| File | Rows |
|---|---|
| `trip_matrix.parquet` | Synthetic demand by station pair |
| `routes.parquet` | Routed station pairs and their directed edge sequences |
| `edge_scores.parquet` | Scored and ranked bike-lane gaps |
| `corridors.parquet` | Ranked corridors assembled from the scored gaps |

The Python API `run_all_scenarios(config, stations=..., station_candidates=..., population=..., edges=...)`
accepts loaded tables and returns a dictionary of DataFrames keyed by those file stems.

### Output: Comparison View

`build_scenario_comparison_view(df_edge_scores, df_corridors, top_k=10, scenario_params=None)` returns one table. Each row is a corridor group (`level == "corridor"`) or a single directed edge (`level == "edge"`) that is in the top `top_k` of at least one scenario.

| Column | Meaning |
|---|---|
| `level`, `item_id` | `corridor` with a key such as `cmp_01`, or `edge` with the `u-v-key` edge ID |
| `label` | `robust` if in the top `top_k` of all three scenarios, otherwise `station_dependent` |
| `n_scenarios_top_k`, `scenarios_top_k` | How many scenarios, and which ones (for example `lane_aware+population_only`) |
| `rank_<scenario>` | Best rank in that scenario; missing if the item does not occur there |
| `volume_<scenario>` | Route volume, edge rows only |
| `corridor_key`, `corridor_label` | The corridor group an edge belongs to and that group's label |
| `edge_ids` | Edges of the corridor group, corridor rows only |

Corridor IDs restart in every scenario (`corr_bl_01`, `corr_la_01`), so top-k corridors of different scenarios are matched when they share a directed edge. The edge rows are there because merging can hide an edge: an edge can be in the top `top_k` of all three scenarios while its corridor is not.

The default `top_k = 10` is the proposal in `docs/specs/evaluation_metrics.md` section 5, awaiting project leader confirmation.

### Comparability check

`check_scenarios_comparable(run_params)` raises `ScenarioComparabilityError` if the random seed, N (`candidate_n`), minimum spacing, walk coverage distance or gravity beta differ between the three scenario runs, or if a scenario or parameter is missing. Build each scenario's parameters from the loaded config with `scenario_run_params_from_config(config)`. Passing them as `scenario_params` makes the comparison view run the check first.

---

## 3. Run with sample data

From the repository root, run:

```bash
PYTHONPATH=src make scenarios SCENARIO_ARGS='--fixtures --output-dir /tmp/bubi-scenarios'
```

The command prints the row count for each output in `/tmp/bubi-scenarios`. The small
sample graph has no node within the routing snap limit of the proposed stations.
Their demand appears in the trip matrix, and the router logs the affected pairs.
Run `PYTHONPATH=src make scenarios` to use the processed tables, including the
station candidates generated by task #39. Use `--config` in `SCENARIO_ARGS` to
run with a different configuration file.

### Inspect the comparison view

Load the scores and corridors generated by the command:

```python
import pandas as pd

from bubi.scenarios import build_scenario_comparison_view

df_edge_scores = pd.read_parquet("/tmp/bubi-scenarios/edge_scores.parquet")
df_corridors = pd.read_parquet("/tmp/bubi-scenarios/corridors.parquet")
view = build_scenario_comparison_view(df_edge_scores, df_corridors, top_k=10)
print(view[["level", "item_id", "label", "scenarios_top_k"]])
```
