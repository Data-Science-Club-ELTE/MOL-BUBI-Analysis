# Traceability Report

Regenerate this file from the repository root with `make traceability-report`.
Without `make`, run `.venv/bin/python scripts/generate_traceability_report.py`
(Windows: `.venv\Scripts\python.exe scripts/generate_traceability_report.py`).
The file is generated; edit `generate_traceability_report` in
`src/bubi/profiling/profiler.py` instead of this file.

**Data source:** `tests/fixtures`, synthetic demo data (D5). The processed data has no `edge_scores`, `corridors`, `station_candidates`, so every table comes from the fixtures. Values here demonstrate the check; they are not results.

This report is the traceability check of `bubi-technical-design.md` section 9.2:
every displayed recommendation must link to its input counts and scoring logic.
Each value below is recomputed from the input tables with the team's scoring
functions and shown next to its stored copy. A value is a mismatch when the two
differ beyond rounding (relative tolerance 1e-9). `n/a` means the value cannot be
obtained (see Gaps); `—` means there is no value, for example an unselected
candidate or lane connectivity in `population_only`, which does not use it.

## Summary

- Top corridors checked: 5 (rank 1 to 10 in each scenario), with 5 edges.
- Selected station candidates checked: 4 (N = 10, spacing 400 m).
- Mismatches: 7.
- Gaps: 0.

## Inputs

| Table | File | Rows | Owner |
|---|---|---|---|
| `edge_scores` | `tests/fixtures/sample_edge_scores.parquet` | 5 | `src/bubi/corridors` |
| `corridors` | `tests/fixtures/sample_corridors.parquet` | 5 | `src/bubi/corridors` |
| `edges` | `tests/fixtures/sample_edges.parquet` | 8 | `src/bubi/network` |
| `station_candidates` | `tests/fixtures/sample_station_candidates.parquet` | 4 | `src/bubi/stations` |
| `routes` | `tests/fixtures/sample_routes.parquet` | 6 | `src/bubi/routing` |
| `stations` | `tests/fixtures/sample_stations.parquet` | 5 | `src/bubi/ingestion` |
| `population` | `tests/fixtures/sample_population.parquet` | 8 | `src/bubi/population` |

## Required fields

| Recommendation | Field | Recomputed with | Required by |
|---|---|---|---|
| corridor | volume | `calculate_edge_route_volumes(routes)` | docs/demo_storyboard.md step 3 |
| corridor | gap length | `edges.length_m` where `has_dedicated_lane` is False | docs/demo_storyboard.md step 3 |
| corridor | continuity factor | `calculate_continuity_factors` | docs/demo_storyboard.md step 3 |
| corridor | score | `detect_gaps_and_score_edges`, `merge_edges_into_corridors` | docs/demo_storyboard.md step 3; docs/evaluation_metrics.md metric 4 |
| corridor | rank | `detect_gaps_and_score_edges`, `merge_edges_into_corridors` | docs/demo_storyboard.md step 3; docs/evaluation_metrics.md metric 4 |
| corridor | robustness label | `build_scenario_comparison_view` | docs/demo_storyboard.md step 3 and step 4; docs/evaluation_metrics.md metric 4 |
| station | population | `population.population` of the candidate cell | docs/demo_storyboard.md step 3; docs/evaluation_metrics.md metric 1 |
| station | lane connectivity | `compute_lane_connectivity(edges, stations)` | docs/demo_storyboard.md step 3 |
| station | score | `select_proposed_stations` | docs/demo_storyboard.md step 3 |
| station | rank | `select_proposed_stations` | docs/evaluation_metrics.md section 1 (selected means `rank` is not null) |

## Top corridors

Score is the sum of the corridor's edge scores (volume x gap length x continuity
factor). Robustness is `robust` when the corridor is in the top 10 of all three
scenarios and `station_dependent` otherwise. The volume and continuity factor of
each edge are in the edge breakdown below.

| Scenario | Corridor | Edges | Gap length (m) | Score stored | Score recomputed | Rank stored | Rank recomputed | Robustness stored | Robustness recomputed | Status | Edge checks |
|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | `corr_bl_01` | `n1-n5-0` | 950 | 171,000 | 171,000 | 1 | 1 | station_dependent | station_dependent | OK | OK |
| baseline | `corr_bl_02` | `n1-n3-0` | 720 | 151,200 | 151,200 | 2 | 2 | station_dependent | station_dependent | OK | OK |
| baseline | `corr_bl_03` | `n2-n1-0` | 450 | 61,453.125 | 61,453.125 | 3 | 3 | station_dependent | station_dependent | OK | OK |
| lane_aware | `corr_la_01` | `n1-n3-0` | 720 | 68,400 | 68,400 | 1 | 1 | station_dependent | station_dependent | OK | OK |
| population_only | `corr_po_01` | `n1-n5-0` | 950 | 133,000 | 133,000 | 1 | 1 | station_dependent | station_dependent | OK | OK |

### Edge breakdown

The contract stores no continuity factor, so the stored value is the one implied
by the stored edge score: score / (volume x gap length). Gap length has no stored
copy; it is `edges.length_m` for an edge without a dedicated lane and 0 otherwise.

| Scenario | Corridor | Edge | Gap length (m) | Volume stored | Volume recomputed | Continuity stored | Continuity recomputed | Edge score stored | Edge score recomputed | Edge rank stored | Edge rank recomputed | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | `corr_bl_01` | `n1-n5-0` | 950 | 180 | 180 | 1 | 1 | 171,000 | 171,000 | 1 | 1 | OK |
| baseline | `corr_bl_02` | `n1-n3-0` | 720 | 210 | 210 | 1 | 1 | 151,200 | 151,200 | 2 | 2 | OK |
| baseline | `corr_bl_03` | `n2-n1-0` | 450 | 115 | 115 | 1.1875 | 1.1875 | 61,453.125 | 61,453.125 | 3 | 3 | OK |
| lane_aware | `corr_la_01` | `n1-n3-0` | 720 | 95 | 95 | 1 | 1 | 68,400 | 68,400 | 1 | 1 | OK |
| population_only | `corr_po_01` | `n1-n5-0` | 950 | 140 | 140 | 1 | 1 | 133,000 | 133,000 | 1 | 1 | OK |

## Selected station candidates

Candidates selected (rank not null) in the stored or the recomputed table. Lane
connectivity is metres of connected dedicated lane within 400 m of the cell centre.
Score and rank are recomputed over the stored candidate pool of the scenario.

| Scenario | Cell | Population stored | Population recomputed | Lane connectivity stored | Lane connectivity recomputed | Score stored | Score recomputed | Rank stored | Rank recomputed | Status |
|---|---|---|---|---|---|---|---|---|---|---|
| lane_aware | `891e037aa0bffff` | 380 | 380 | 0.85 | 728.7259 | 0.81 | 0.905 | 1 | 1 | **MISMATCH**: lane connectivity, score |
| lane_aware | `891e037ae63ffff` | 710 | 710 | 0.4 | 0 | 0.55 | 0 | 2 | — | **MISMATCH**: lane connectivity, score, rank |
| population_only | `891e037ae63ffff` | 710 | 710 | — | — | 0.95 | 1 | 1 | 1 | **MISMATCH**: score |
| population_only | `891e037aa0bffff` | 380 | 380 | — | — | 0.52 | 0.905 | 2 | 2 | **MISMATCH**: score |

## Mismatches

| Table | Scenario | Item | Field | Stored | Recomputed | Owner |
|---|---|---|---|---|---|---|
| `station_candidates` | lane_aware | `891e037aa0bffff` | lane connectivity | 0.85 | 728.7259 | `src/bubi/stations` |
| `station_candidates` | lane_aware | `891e037aa0bffff` | score | 0.81 | 0.905 | `src/bubi/stations` |
| `station_candidates` | lane_aware | `891e037ae63ffff` | lane connectivity | 0.4 | 0 | `src/bubi/stations` |
| `station_candidates` | lane_aware | `891e037ae63ffff` | score | 0.55 | 0 | `src/bubi/stations` |
| `station_candidates` | lane_aware | `891e037ae63ffff` | rank | 2 | — | `src/bubi/stations` |
| `station_candidates` | population_only | `891e037ae63ffff` | score | 0.95 | 1 | `src/bubi/stations` |
| `station_candidates` | population_only | `891e037aa0bffff` | score | 0.52 | 0.905 | `src/bubi/stations` |

## Actions for owners

- `src/bubi/stations`: 7 stored value(s) in `station_candidates` (`tests/fixtures/sample_station_candidates.parquet`) differ from the value recomputed by the team's functions (lane connectivity, rank, score). Rebuild the table with those functions, or correct its inputs, then regenerate this report.

## Gaps

None.
