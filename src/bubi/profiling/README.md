# Module: Data Profiling & Traceability (`src/bubi/profiling`)

**Owner**: BA / Data Science & BA / Data Analysis  
**Collaborators**: Project Leader, Geoinformatics MSc, Data Science MSc

---

## 1. Objective

1. **Data Dictionary**: Document descriptions, units, coordinate systems, and nullability constraints for all 7 contract tables.
2. **Quality Profiling**: Check station coordinate sanity (Budapest bounding box), H3 resolution conformity, duplicate edge geometries, and null values.
3. **Traceability Auditing**: Validate Section 9 requirements: ensure every corridor and station recommendation can be traced to its input demand and scoring formulas.
4. **Deliverables**: Technical report appendix, data profiling notebook/script, executive summary slides.

---

## 2. How to Develop Independently

1. Profile sample fixtures in `tests/fixtures/`:
   ```python
   from bubi.contracts.io import load_contract_table
   from bubi.profiling.profiler import profile_dataset

   df_stations = load_contract_table("stations", "tests/fixtures/sample_stations.parquet")
   report = profile_dataset(df_stations, "stations")
   print(report)
   ```
2. Build validation assertions into `tests/test_profiling.py`.

---

## 3. Traceability Report

The traceability report is the traceability check of `bubi-technical-design.md` §9.2: every displayed recommendation must link to its input counts and scoring logic. It recomputes each top corridor and each selected station candidate from the input tables with the team's own functions, shows the stored and recomputed values side by side, and flags every difference.

### Generate it

Run from the repository root after `make install`:

```bash
make traceability-report
```

Without `make` (for example on Windows), run the same script with the project Python:

```bash
.venv/bin/python scripts/generate_traceability_report.py          # macOS / Linux
.venv\Scripts\python.exe scripts/generate_traceability_report.py  # Windows
```

The script writes `docs/reports/traceability_report.md` and prints the source and the number of corridors, stations, mismatches and gaps. Options and their defaults: `--processed-dir data/processed`, `--fixtures-dir tests/fixtures`, `--config config/default_config.yaml`, `--top-k 10` and `--out docs/reports/traceability_report.md`. N and station spacing come from `station_scoring.candidate_n` and `station_scoring.min_spacing_m` in `config/default_config.yaml`.

### Inputs

| Table | Needed for | If missing |
|---|---|---|
| `edge_scores`, `corridors`, `edges`, `station_candidates` | Required: stored values and the street graph | Gap; the affected section is empty or not checked |
| `routes` | Volume, continuity factor, recomputed corridor score, rank and robustness | Gap; corridor values `not checked` |
| `stations` | Lane connectivity (`lane_aware`) | Gap; lane connectivity and `lane_aware` scores `not checked` |
| `population` | Candidate population and station scores | Gap; station population and scores `not checked` |

All tables come from one directory, so stored and recomputed values use the same street graph. `data/processed/<table>.parquet` is used when it holds all four required tables; otherwise every table comes from `tests/fixtures/sample_<table>.parquet`, and the report states "synthetic demo data (D5)" at the top. Every table is validated against its Pandera schema in `src/bubi/contracts/schemas.py` (`EdgeScoresSchema`, `CorridorsSchema`, `StationCandidatesSchema` and the others); a schema violation raises `pandera.errors.SchemaError` instead of producing a report.

### What is recomputed

| Recommendation | Field | Recomputed with |
|---|---|---|
| Corridor (rank ≤ k, default k = 10) | volume | `calculate_edge_route_volumes(routes)` |
| | gap length | `edges.length_m` where `has_dedicated_lane` is False |
| | continuity factor | `calculate_continuity_factors` (the contract stores none; the stored side is implied as score / (volume x gap length)) |
| | score, rank | `detect_gaps_and_score_edges`, then `merge_edges_into_corridors` |
| | robustness label | `build_scenario_comparison_view` (needs all three scenarios) |
| Selected station candidate | population | `population.population` of the cell |
| | lane connectivity | `compute_lane_connectivity` from `edges` and `stations` |
| | score, rank | `select_proposed_stations` over the stored candidate pool |

The field list follows `docs/plans/demo_storyboard.md` (steps 3 and 4) and `docs/specs/evaluation_metrics.md` (metrics 1 and 4); the report repeats it with these sources.

### Read the result

- **Mismatches** list each stored value that differs from its recomputed value, with the owning module of the table.
- **Gaps** list missing tables or fields and the owning module: `routes` → `src/bubi/routing`, `stations` → `src/bubi/ingestion`, `population` → `src/bubi/population`, `corridors` and `edge_scores` → `src/bubi/corridors`, `station_candidates` → `src/bubi/stations`, `edges` → `src/bubi/network`, fewer than three scenarios → `src/bubi/scenarios`.
- **Actions for owners** groups both by module.

### Use it from Python

```python
from pathlib import Path

from bubi.profiling.profiler import generate_traceability_report, load_traceability_inputs

inputs = load_traceability_inputs(Path("data/processed"), Path("tests/fixtures"))
report = generate_traceability_report(inputs)
print(len(report["corridors"]), len(report["stations"]), len(report["mismatches"]))
```

The function returns data only (`corridors`, `corridor_edges`, `stations`, `mismatches`, `gaps` and the rendered `markdown`); the script writes the file. Tests are in `tests/test_profiling.py`.
