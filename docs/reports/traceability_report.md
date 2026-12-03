# Traceability Report

Regenerate this file from the repository root with `make traceability-report`.
Without `make`, run `.venv/bin/python scripts/generate_traceability_report.py`
(Windows: `.venv\Scripts\python.exe scripts/generate_traceability_report.py`).
The file is generated; edit `generate_traceability_report` in
`src/bubi/profiling/profiler.py` instead of this file.

**Data source:** `tests/fixtures`, synthetic demo data (D5). The processed data has no `station_candidates`, so every table comes from the fixtures. Values here demonstrate the check; they are not results.

This report is the traceability check of `bubi-technical-design.md` section 9.2:
every displayed recommendation must link to its input counts and scoring logic.
Each value below is recomputed from the input tables with the team's scoring
functions and shown next to its stored copy. A value is a mismatch when the two
differ beyond rounding (relative tolerance 1e-9). `n/a` means the value cannot be
obtained (see Gaps); `—` means there is no value, for example an unselected
candidate or lane connectivity in `population_only`, which does not use it.

## Summary

- Top corridors checked: 15 (rank 1 to 10 in each scenario), with 15 edges.
- Selected station candidates checked: 4 (N = 10, spacing 400 m).
- Mismatches: 0.
- Gaps: 0.

## Inputs

| Table | File | Rows | Owner |
|---|---|---|---|
| `edge_scores` | `tests/fixtures/sample_edge_scores.parquet` | 15 | `src/bubi/corridors` |
| `corridors` | `tests/fixtures/sample_corridors.parquet` | 15 | `src/bubi/corridors` |
| `edges` | `tests/fixtures/sample_edges.parquet` | 8 | `src/bubi/network` |
| `station_candidates` | `tests/fixtures/sample_station_candidates.parquet` | 6 | `src/bubi/stations` |
| `routes` | `tests/fixtures/sample_routes.parquet` | 106 | `src/bubi/routing` |
| `stations` | `tests/fixtures/sample_stations.parquet` | 5 | `src/bubi/ingestion` |
| `population` | `tests/fixtures/sample_population.parquet` | 8 | `src/bubi/population` |

## Required fields

| Recommendation | Field | Recomputed with | Required by |
|---|---|---|---|
| corridor | volume | `calculate_edge_route_volumes(routes)` | docs/plans/demo_storyboard.md step 3 |
| corridor | gap length | `edges.length_m` where `has_dedicated_lane` is False | docs/plans/demo_storyboard.md step 3 |
| corridor | continuity factor | `calculate_continuity_factors` | docs/plans/demo_storyboard.md step 3 |
| corridor | score | `detect_gaps_and_score_edges`, `merge_edges_into_corridors` | docs/plans/demo_storyboard.md step 3; docs/specs/evaluation_metrics.md metric 4 |
| corridor | rank | `detect_gaps_and_score_edges`, `merge_edges_into_corridors` | docs/plans/demo_storyboard.md step 3; docs/specs/evaluation_metrics.md metric 4 |
| corridor | robustness label | `build_scenario_comparison_view` | docs/plans/demo_storyboard.md step 3 and step 4; docs/specs/evaluation_metrics.md metric 4 |
| station | population | `population.population` of the candidate cell | docs/plans/demo_storyboard.md step 3; docs/specs/evaluation_metrics.md metric 1 |
| station | lane connectivity | `compute_lane_connectivity(edges, stations)` | docs/plans/demo_storyboard.md step 3 |
| station | score | `select_proposed_stations` | docs/plans/demo_storyboard.md step 3 |
| station | rank | `select_proposed_stations` | docs/specs/evaluation_metrics.md section 1 (selected means `rank` is not null) |

## Top corridors

Score is the sum of the corridor's edge scores (volume x gap length x continuity
factor). Robustness is `robust` when the corridor is in the top 10 of all three
scenarios and `station_dependent` otherwise. The volume and continuity factor of
each edge are in the edge breakdown below.

| Scenario | Corridor | Edges | Gap length (m) | Score stored | Score recomputed | Rank stored | Rank recomputed | Robustness stored | Robustness recomputed | Status | Edge checks |
|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | `corr_bl_01` | `n1-n5-0` | 950 | 39,723.8981 | 39,723.8981 | 1 | 1 | robust | robust | OK | OK |
| baseline | `corr_bl_02` | `n5-n1-0` | 950 | 37,996.772 | 37,996.772 | 2 | 2 | robust | robust | OK | OK |
| baseline | `corr_bl_03` | `n2-n1-0` | 450 | 21,041.5043 | 21,041.5043 | 3 | 3 | robust | robust | OK | OK |
| baseline | `corr_bl_04` | `n3-n1-0` | 720 | 14,681.8565 | 14,681.8565 | 4 | 4 | robust | robust | OK | OK |
| baseline | `corr_bl_05` | `n1-n3-0` | 720 | 14,117.1697 | 14,117.1697 | 5 | 5 | robust | robust | OK | OK |
| lane_aware | `corr_la_01` | `n1-n5-0` | 950 | 39,693.1956 | 39,693.1956 | 1 | 1 | robust | robust | OK | OK |
| lane_aware | `corr_la_02` | `n5-n1-0` | 950 | 37,967.4044 | 37,967.4044 | 2 | 2 | robust | robust | OK | OK |
| lane_aware | `corr_la_03` | `n2-n1-0` | 450 | 21,777.5486 | 21,777.5486 | 3 | 3 | robust | robust | OK | OK |
| lane_aware | `corr_la_04` | `n3-n1-0` | 720 | 14,014.7083 | 14,014.7083 | 4 | 4 | robust | robust | OK | OK |
| lane_aware | `corr_la_05` | `n1-n3-0` | 720 | 13,475.6811 | 13,475.6811 | 5 | 5 | robust | robust | OK | OK |
| population_only | `corr_po_01` | `n5-n1-0` | 950 | 42,004.6377 | 42,004.6377 | 1 | 1 | robust | robust | OK | OK |
| population_only | `corr_po_02` | `n1-n5-0` | 950 | 40,204.439 | 40,204.439 | 2 | 2 | robust | robust | OK | OK |
| population_only | `corr_po_03` | `n3-n1-0` | 720 | 34,921.6258 | 34,921.6258 | 3 | 3 | robust | robust | OK | OK |
| population_only | `corr_po_04` | `n1-n3-0` | 720 | 31,787.6337 | 31,787.6337 | 4 | 4 | robust | robust | OK | OK |
| population_only | `corr_po_05` | `n2-n1-0` | 450 | 26,806.2013 | 26,806.2013 | 5 | 5 | robust | robust | OK | OK |

### Edge breakdown

The contract stores no continuity factor, so the stored value is the one implied
by the stored edge score: score / (volume x gap length). Gap length has no stored
copy; it is `edges.length_m` for an edge without a dedicated lane and 0 otherwise.

| Scenario | Corridor | Edge | Gap length (m) | Volume stored | Volume recomputed | Continuity stored | Continuity recomputed | Edge score stored | Edge score recomputed | Edge rank stored | Edge rank recomputed | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | `corr_bl_01` | `n1-n5-0` | 950 | 38.7846 | 38.7846 | 1.0781 | 1.0781 | 39,723.8981 | 39,723.8981 | 1 | 1 | OK |
| baseline | `corr_bl_02` | `n5-n1-0` | 950 | 38.7846 | 38.7846 | 1.0312 | 1.0312 | 37,996.772 | 37,996.772 | 2 | 2 | OK |
| baseline | `corr_bl_03` | `n2-n1-0` | 450 | 41.5635 | 41.5635 | 1.125 | 1.125 | 21,041.5043 | 21,041.5043 | 3 | 3 | OK |
| baseline | `corr_bl_04` | `n3-n1-0` | 720 | 16.7315 | 16.7315 | 1.2188 | 1.2188 | 14,681.8565 | 14,681.8565 | 4 | 4 | OK |
| baseline | `corr_bl_05` | `n1-n3-0` | 720 | 16.7315 | 16.7315 | 1.1719 | 1.1719 | 14,117.1697 | 14,117.1697 | 5 | 5 | OK |
| lane_aware | `corr_la_01` | `n1-n5-0` | 950 | 38.7546 | 38.7546 | 1.0781 | 1.0781 | 39,693.1956 | 39,693.1956 | 1 | 1 | OK |
| lane_aware | `corr_la_02` | `n5-n1-0` | 950 | 38.7546 | 38.7546 | 1.0312 | 1.0312 | 37,967.4044 | 37,967.4044 | 2 | 2 | OK |
| lane_aware | `corr_la_03` | `n2-n1-0` | 450 | 43.0174 | 43.0174 | 1.125 | 1.125 | 21,777.5486 | 21,777.5486 | 3 | 3 | OK |
| lane_aware | `corr_la_04` | `n3-n1-0` | 720 | 15.9712 | 15.9712 | 1.2188 | 1.2188 | 14,014.7083 | 14,014.7083 | 4 | 4 | OK |
| lane_aware | `corr_la_05` | `n1-n3-0` | 720 | 15.9712 | 15.9712 | 1.1719 | 1.1719 | 13,475.6811 | 13,475.6811 | 5 | 5 | OK |
| population_only | `corr_po_01` | `n5-n1-0` | 950 | 40.4255 | 40.4255 | 1.0938 | 1.0938 | 42,004.6377 | 42,004.6377 | 1 | 1 | OK |
| population_only | `corr_po_02` | `n1-n5-0` | 950 | 40.4255 | 40.4255 | 1.0469 | 1.0469 | 40,204.439 | 40,204.439 | 2 | 2 | OK |
| population_only | `corr_po_03` | `n3-n1-0` | 720 | 39.7967 | 39.7967 | 1.2188 | 1.2188 | 34,921.6258 | 34,921.6258 | 3 | 3 | OK |
| population_only | `corr_po_04` | `n1-n3-0` | 720 | 39.7967 | 39.7967 | 1.1094 | 1.1094 | 31,787.6337 | 31,787.6337 | 4 | 4 | OK |
| population_only | `corr_po_05` | `n2-n1-0` | 450 | 51.5194 | 51.5194 | 1.1562 | 1.1562 | 26,806.2013 | 26,806.2013 | 5 | 5 | OK |

## Selected station candidates

Candidates selected (rank not null) in the stored or the recomputed table. Lane
connectivity is metres of connected dedicated lane within 400 m of the cell centre.
Score and rank are recomputed over the stored candidate pool of the scenario.

| Scenario | Cell | Population stored | Population recomputed | Lane connectivity stored | Lane connectivity recomputed | Score stored | Score recomputed | Rank stored | Rank recomputed | Status |
|---|---|---|---|---|---|---|---|---|---|---|
| lane_aware | `891e037aa0bffff` | 380 | 380 | 728.7259 | 728.7259 | 0.905 | 0.905 | 1 | 1 | OK |
| population_only | `891e037ae63ffff` | 710 | 710 | — | — | 1 | 1 | 1 | 1 | OK |
| population_only | `891e037aa0bffff` | 380 | 380 | — | — | 0.905 | 0.905 | 2 | 2 | OK |
| population_only | `891e037aa4bffff` | 250 | 250 | — | — | 0.8414 | 0.8414 | 3 | 3 | OK |

## Mismatches

None.

## Actions for owners

None.

## Gaps

None.
