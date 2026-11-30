# Evaluation Report and Evidence Pack

Issue: #75 · Owner: Aizirek Muradylova (BA / Data Analysis)
Version: 1.0 (Week 5) · Date: 29 November 2026 · Status: fixture run; cross-check with the merged technical report pending

This report computes every metric in `docs/evaluation_metrics.md` on the committed test
fixtures, shows the dashboard screens the demo depends on, and lists what will change once
real tables replace the fixtures. The method and the report structure are final; only the
data underneath is expected to change.

**Every number here is fixture-scale synthetic demonstration data (design decision D5).**
The fixtures are 5 stations, 8 population cells and 8 street edges in central Budapest. They
show that the calculations work. They say nothing about Budapest.

Abbreviations: H3 is the hexagonal grid used for population cells (resolution 9, cells of
about 0.1 km²). D-numbers are design decisions in `bubi-technical-design.md` section 2.
M-numbers are metric IDs from `docs/evaluation_metrics.md`.

## Contents

1. [How to reproduce](#1-how-to-reproduce)
2. [Data source](#2-data-source)
3. [Results](#3-results)
4. [Evidence: dashboard screenshots](#4-evidence-dashboard-screenshots)
5. [Numbers expected to move with real data](#5-numbers-expected-to-move-with-real-data)
6. [Cross-check against the technical report](#6-cross-check-against-the-technical-report)
7. [Blockers and dependencies](#7-blockers-and-dependencies)
8. [Known issues](#8-known-issues)

---

## 1. How to reproduce

Run from the repository root after `make install`.

**Metrics (section 3).** This prints every table in section 3.

```powershell
# Windows (run for this report)
.venv\Scripts\python.exe scripts/compute_evaluation_metrics.py
```

```bash
# macOS / Linux (same script, not run for this report)
.venv/bin/python scripts/compute_evaluation_metrics.py
```

The script reads `tests/fixtures/sample_*.parquet` and validates each table against its
contract schema, including `EdgeScoresSchema`, `CorridorsSchema` and
`StationCandidatesSchema`. Parameters come from `config/default_config.yaml`. Optional
flags: `--data-dir`, `--config`, `--top-k`.

**Check that this report is current.** `tests/test_evaluation_metrics.py` fails if section
3 no longer matches the script's output. After any data change, rerun the script and paste
its output into section 3.

```powershell
.venv\Scripts\python.exe -m pytest tests/test_evaluation_metrics.py -v
```

**Dashboard on fixtures (section 4).** `BUBI_DATA_DIR` makes the dashboard read every
table from the fixtures. Without it, the dashboard prefers any file in `data/processed/` and
shows a mix of real and fixture tables.

```powershell
# Windows (exact command used for the screenshots)
$env:BUBI_DATA_DIR = "tests/fixtures"; .venv\Scripts\python.exe -m streamlit run src/bubi/dashboard/app.py --server.headless true --server.port 8501 --browser.gatherUsageStats false
```

```bash
# macOS / Linux equivalent (not run for this report; make is not installed on the Windows machine used)
BUBI_DATA_DIR=tests/fixtures make dashboard
```

Then open <http://localhost:8501>.

## 2. Data source

| Table | File | Status |
|---|---|---|
| `stations` | `tests/fixtures/sample_stations.parquet` | fixture, 5 stations |
| `population` | `tests/fixtures/sample_population.parquet` | fixture, 8 H3 cells |
| `edges` | `tests/fixtures/sample_edges.parquet` | fixture, 8 directed edges |
| `station_candidates` | `tests/fixtures/sample_station_candidates.parquet` | fixture, typed by hand (section 8) |
| `routes` | `tests/fixtures/sample_routes.parquet` | fixture, synthetic routes (D5) |
| `edge_scores` | `tests/fixtures/sample_edge_scores.parquet` | fixture |
| `corridors` | `tests/fixtures/sample_corridors.parquet` | fixture |
| `trip_matrix` | `tests/fixtures/sample_trip_matrix.parquet` | fixture, synthetic gravity trips (D5) |

`scripts/generate_fixtures.py` builds these files, and CI regenerates them before the
tests. I regenerated them and compared the result with the committed files: every table is
identical (for `edges`, all columns except `geometry`, which I did not compare) except
`trip_matrix`, which differs by less than 1e-11 trips per row. That is
floating-point noise and does not change any rounded number in this report.

The scenario comparison input is `build_scenario_comparison_view` in
`src/bubi/scenarios/runner.py`. This is the W5-2 output, issue #73, merged in PR #85. Its
top-k cut-off is k = 10 (`docs/evaluation_metrics.md` section 5). Walk distance (350 m),
N = 10 and the gravity scaling k = 0.05 come from `config/default_config.yaml`.

All distances are straight-line distances in EPSG:23700 (D14, D15). A proposed station sits
at the centre of its H3 cell, as in the dashboard.

## 3. Results

How to read the tables:

- **Absolute and per newly served person.** Design doc section 7.3 asks for both. The table
  "Absolute and per newly served person" divides each absolute number by the scenario's
  newly served population (M1).
- **M3 is shown twice, as decided for this report.** One row divides M1 by N = 10, the
  configured number of new stations, as the specification says. The other divides it by
  the 2 stations the fixture actually proposes.
- **M11 is not meaningful on fixtures.** The formula subtracts baseline trips (625) from the
  scenario's trips in `routes`. The `routes` fixture holds only the trips to the new
  station for `lane_aware` (95) and `population_only` (140), not each scenario's full trip
  set. So the formula gives a negative number. The side-note row reads those rows as
  *added* trips instead. The D10 row shows what the gravity model predicts: added trips are
  0.05 times the newly served population.
- **n/a (baseline)** marks metrics the specification leaves undefined for `baseline`,
  because nothing is newly served there.
- **The cross-check table** shows what M1 would be if the stations module picked the
  `population_only` stations itself, which is how the technical report does it (section 6).

### Generated tables

#### Inputs and parameters

| Item | Value |
|---|---|
| `stations` rows | 5 |
| `population` rows | 8 |
| `edges` rows | 8 |
| `station_candidates` rows | 4 |
| `routes` rows | 6 |
| `edge_scores` rows | 5 |
| `corridors` rows | 5 |
| `trip_matrix` rows | 20 |
| Total population in the fixture | 4,095 |
| Walk coverage distance (m) | 350 |
| N proposed stations (config) | 10 |
| Top-k cut-off | 10 |
| Gravity scaling k (D10) | 0.05 |

#### Results per metric

| ID | Metric (unit) | baseline | lane_aware | population_only |
|---|---|---|---|---|
| M1 | Newly served population (persons) | 0 | 1,090 | 1,090 |
| M2 | Share of fixture population within walk distance (%) | 67.3% | 93.9% | 93.9% |
| M3 | Newly served per new station, M1 / N with N = 10 (persons) | n/a (baseline) | 109.0 | 109.0 |
| M3 | Newly served per new station, M1 / stations actually proposed (persons) | n/a (baseline) | 545.0 (M1 / 2) | 545.0 (M1 / 2) |
| M5 | Top-10 corridor length (km) | 2.12 | 0.72 | 0.95 |
| M6 | Newly served population per km of top-k corridor (persons/km) | n/a (baseline) | 1,513.89 | 1,147.37 |
| M7 | Route volume on top-k edges per km of top-k corridor (trips/km) | 238.21 | 131.94 | 147.37 |
| M10 | Total synthetic trips in `trip_matrix` (trips) | 137.75 | not computable, see below | not computable, see below |
| M11 | Demand per newly served person, formula as specified (trips/person); not meaningful on fixtures | n/a (baseline) | -0.486 | -0.445 |
| M12 | Unroutable station pairs and dropped trips | 0 of 20 pairs; 0.00 of 137.75 trips dropped | not computable, see below | not computable, see below |

#### Absolute and per newly served person (design doc section 7.3)

| Measure | lane_aware absolute | lane_aware per newly served person | population_only absolute | population_only per newly served person |
|---|---|---|---|---|
| Added synthetic trips vs baseline, `routes` formula (trips), M11; not meaningful on fixtures | -530.00 | -0.486 | -485.00 | -0.445 |
| Side note: trips in the scenario's `routes` rows, read as added trips (trips) | 95.00 | 0.087 | 140.00 | 0.128 |
| D10 expectation: added trips = 0.05 x M1 (trips) | 54.50 | 0.050 | 54.50 | 0.050 |
| Top-10 corridor length (m) | 720 | 0.661 | 950 | 0.872 |
| Route volume on top-10 corridor edges (trips) | 95.00 | 0.087 | 140.00 | 0.128 |

#### Top-10 overlap and robustness (M13, M14)

| Comparison | Value (top-10 corridor edges) |
|---|---|
| Jaccard, baseline vs lane_aware | 0.33 |
| Jaccard, baseline vs population_only | 0.33 |
| Jaccard, lane_aware vs population_only | 0.00 |
| Robust corridor share (in the top-k of all three) | 0.00 |

Labels from `build_scenario_comparison_view` (W5-2, issue #73):

| Level | Label | Items |
|---|---|---|
| corridor | station_dependent | 3 |
| edge | station_dependent | 3 |

#### Cross-check: population_only re-selected by the stations module

| Station set | Stations | Cells (rank order) | M1 (persons) |
|---|---|---|---|
| `station_candidates` fixture (used above) | 2 | `891e037ae63ffff`, `891e037aa0bffff` | 1,090 |
| `select_proposed_stations` on the fixture population | 3 | `891e037ae63ffff`, `891e037aa0bffff`, `891e037aa4bffff` | 1,340 |

#### Not computable on the fixture run

| ID | Metric | Reason |
|---|---|---|
| M10 | Total synthetic trips for lane_aware, population_only | The `trip_matrix` fixture has rows for `baseline` only; the scenario runner (#61) that would produce the others is a stub. |
| M12 | Unroutable pairs for lane_aware, population_only | No trip matrix rows and no station rows for the proposed stations exist until the scenario runner (#61) is implemented. |
| M4 | Network walking distance vs straight-line buffer | No walking network is built; straight-line distance (D15) is used instead. |
| M8 | Gap share of trips | Deferred in the specification without an exact formula; computing it here would invent a definition. |
| M9 | Corridor continuity index (city level) | Only the edge-level continuity factor is defined (design doc section 15); the city-level metric is deferred until processed edges and routed volumes exist. |
| M15, M16 | Parameter sensitivity across a grid | Defined as an offline analysis for the methodology appendix, not a pipeline metric. |
| M13/M14 seeds | Top-k overlap across random seeds | The demand model is deterministic and ignores the seed (D16), so the overlap is 1.0 by construction; there is nothing to measure. |

### What the fixture results show

- **M1 is the same in both expansion scenarios** because both propose the same two cells,
  only in a different order. Any M1-based difference between `lane_aware` and
  `population_only` on fixtures therefore comes from the corridors, not the stations.
- **M6 favours `lane_aware`** (1,513.89 against 1,147.37 people per km). Its single top
  corridor is shorter (720 m against 950 m). This is the comparison design doc section 7.3
  asks for, but with one corridor per scenario it is a demonstration of the calculation,
  not evidence.
- **Every top-10 corridor and edge is `station_dependent`.** No edge is in the top 10 of
  all three scenarios, so the robust share (M13) is 0.00. The two expansion scenarios share
  no top edge (Jaccard 0.00), and each shares one of three edges with `baseline` (0.33).
- **M12 routes every baseline pair.** All 20 baseline station pairs in the trip matrix can
  be routed on the fixture network, so no trips are dropped.

## 4. Evidence: dashboard screenshots

All screenshots come from the dashboard on **develop commit `c6930b3`**. This branch does
not change any dashboard code. The dashboard ran on fixtures only, with the command in
section 1. Each image keeps the page header, so the D5 badge **"Synthetic demo data (D5) ·
sample fixtures"** is visible in every screenshot. I checked each image by eye.

Images were captured in headless Microsoft Edge at a page width of 1,600 px. A one-off
helper script, not committed, made the same clicks listed below. Images 03b and 04 join the
page header to the part of the page they show. To recapture by hand: start the dashboard
with the section 1 command, apply the settings in the table, and take a screenshot that
includes the header. Settings not listed keep their defaults: basemap OpenStreetMap,
"Population (H3 cells)" off, "Top corridors to show" 10.

| File | Storyboard step | Named fixture scenario | Sidebar settings | What it shows |
|---|---|---|---|---|
| `evidence/01_baseline_stations_lanes_routes.png` | 1 | `baseline` | Existing stations on, Bike-lane coverage on, Synthetic routes on, Top corridors off | 5 stations, lane status per direction, synthetic route volume (the legend also reads "Synthetic demo data (D5): not observed cycling") |
| `evidence/02_baseline_lane_coverage_vs_top_corridors.png` | 2 | `baseline` | Existing stations off, Proposed stations off, Bike-lane coverage on, Synthetic routes off, Top corridors on | Lane coverage against the 3 baseline top corridors |
| `evidence/03a_lane_aware_top_corridors.png` | 3 | `lane_aware` | Existing stations on, **Proposed stations off**, Bike-lane coverage on, Synthetic routes off, Top corridors on; tab "Top corridors" | The `lane_aware` top corridor and the corridors table |
| `evidence/03b_lane_aware_station_candidates.png` | 3 | `lane_aware` | As 03a; tab "Station candidates" | The two proposed `lane_aware` stations with population, lane connectivity, score and rank |
| `evidence/04_scenario_comparison.png` | 4 | `lane_aware` selected; the area shows all three | As 03a | Three scenario maps and the comparison table (proposed stations, corridors, synthetic trips) |

"Proposed stations" is off in 03a, 03b and 04 because of a dashboard bug: with it on, the
`lane_aware` and `population_only` maps do not draw at all (section 8, issue K5). The
proposed stations are shown in the table in 03b instead.

The dashboard does not yet show M1, M6, M11, M13 or the robust and station-dependent
labels, and its "Show difference vs baseline" checkbox is still disabled. Those screens
wait on #79 (section 7). This report gives their numbers in section 3.

### 01: Stations, lanes and synthetic routes (`baseline`)

![Baseline: stations, bike-lane coverage and synthetic routes](evidence/01_baseline_stations_lanes_routes.png)

### 02: Lane coverage against top corridors (`baseline`)

![Baseline: lane coverage against top corridors](evidence/02_baseline_lane_coverage_vs_top_corridors.png)

### 03a: Top corridors (`lane_aware`)

![lane_aware: top corridor on the map and in the corridors table](evidence/03a_lane_aware_top_corridors.png)

### 03b: Station candidates (`lane_aware`)

![lane_aware: station candidates table](evidence/03b_lane_aware_station_candidates.png)

### 04: Scenario comparison

![Scenario comparison: three maps and the comparison table](evidence/04_scenario_comparison.png)

The dashboard numbers agree with section 3:

- Corridor km without a lane: 2.12 km on `baseline` (screens 01, 02) and 0.72 km on
  `lane_aware` (03a). These match M5.
- Synthetic trips: 625, 95 and 140 (screen 04). These match the `routes` totals behind M11.
- "Population in proposed cells", 1,090 on `lane_aware`: this is the population of the two
  proposed cells themselves, not M1. It equals M1 on the fixtures only because no other
  fixture cell is within 350 m of a proposed station.

## 5. Numbers expected to move with real data

Real data arrives in two steps. **Real edges** (`data/processed/edges.parquet`, already
tracked on develop) change lane status, routing and corridors. **Real scenario outputs**
(station candidates, routes, edge scores and corridors for all three scenarios, from #61
and the pipeline) replace the remaining fixtures. Real stations (704) and real population
are already in `data/processed/`, but this report does not use them, because the scenario
tables they would be combined with do not exist yet.

| Metric | Moves with real edges? | Why |
|---|---|---|
| M1 newly served, M3 per station | `lane_aware`: yes. `population_only`: no, only with real candidates | `lane_aware` siting multiplies population by lane connectivity, which is measured on edges. `population_only` siting uses only stations and population, so it moves when real candidates replace the fixture, not because of edges. |
| M2 share served | `baseline`: no. Expansions: as M1 | Coverage uses straight-line distance to stations, not the network. For scale: the technical report generator gives 24.6% for real stations and population at 350 m (section 6), against 67.3% on fixtures. |
| M5 corridor length, M6 people per km, M7 volume per km | Yes | Corridors are gaps (edges without a dedicated lane) scored by route volume. Real lane tags and real routes change which edges are gaps, their volumes and their lengths. |
| M10 total synthetic trips | No | The gravity model uses stations and population only. It moves from fixture to real scale when the real trip matrix is used, not because of edges. |
| M11 demand per newly served person | Indirectly | It becomes meaningful only when each scenario has its full `routes` table (#61). Its size then follows D10 (about 0.05 trips per newly served person) and M1. |
| M12 unroutable pairs and dropped trips | Yes | It depends directly on snapping stations to real graph nodes and on whether paths exist in the real network. On 8 fixture edges every pair connects. |
| M13 robust share, M14 Jaccard overlap | Yes | Both compare top-10 corridors. With one or three corridors per scenario, the fixture result (all `station_dependent`) says nothing about Budapest. |
| M4 walking distance | Becomes computable | It needs a walking network, which is not built yet. |

## 6. Cross-check against the technical report

**Status: #74 is closed and `docs/technical_report.md` is merged via PR #100.** The
cross-check below was run against the pre-merge branch `technical-report` (commit
`bdc82c6`). It has not been rerun against the merged report; X1 and X2 remain to be
checked against that version.

For this cross-check, I exported that branch into a temporary folder outside this
repository, ran its generator, and deleted the folder afterwards. It ran twice:

- **Run A, fixtures only** (its `data/processed/` removed): directly comparable with section 3.
- **Run B, the branch as committed**: real stations, population, edges and trip matrix
  from its `data/processed/`, with fixtures for the scenario tables.

Command used in each copy, on Windows, with `PYTHONPATH` set to the copy's `src`:

```powershell
.venv\Scripts\python.exe scripts/technical_report.py
```

### Agreements (run A against this report)

| Number | This report | Technical report, run A | Result |
|---|---|---|---|
| Fixture population | 4,095 | 4,095 | agree |
| `baseline` population within 350 m, H3 resolution 9 (M2) | 67.3% | 67.3% (2,755 people) | agree |
| Total synthetic trips in `trip_matrix`, `baseline` (M10) | 137.75 | 137.8 | agree (rounding) |
| `lane_aware` proposed cells | `891e037aa0bffff`, `891e037ae63ffff` | same, same order | agree |
| Top corridors per scenario | 3, 1, 1 | 3, 1, 1, same IDs and scores | agree |
| Robust vs station-dependent labels, top 10 | 3 corridor + 3 edge, all `station_dependent` | same | agree |

### Disagreements

| # | Disagreement | Resolution |
|---|---|---|
| X1 | **`population_only` stations.** This report uses the `station_candidates` fixture: 2 stations, M1 = 1,090. The technical report re-selects with the stations module (`filter_candidate_cells`, `select_proposed_stations`): 3 stations, adding `891e037aa4bffff` (250 people). That gives M1 = 1,340. | **Explained, decision open.** Both are correct for their inputs. Issue #75 names the fixture `station_candidates` as input, so section 3 uses it and reports the module result in the cross-check table. The cause is the hand-typed fixture (section 8, K1). **Needs a decision from Gulzina (#74) and the fixture owner:** should both reports use the module selection, or a regenerated fixture? |
| X2 | **Out-of-date text in the technical report.** It says no street network (`edges.parquet`) exists and that lane connectivity needs real edges "which do not exist yet". But `data/processed/edges.parquet` is tracked on develop and on its own branch. | **For Gulzina (#74)** to update. No number in this report depends on it. |

The technical report does not report M1, M3, M5, M6, M7, M11, M12 or the Jaccard overlap
(M14), so those cannot be cross-checked yet. Run B is real-scale for stations, population
and trips, so it is not comparable with this fixture-scale report. Its 24.6% `baseline`
coverage is quoted only as a scale example in section 5.

Issue #75 requires all disagreements to be resolved before merge. Rerun this cross-check
against the merged report, then close X1 and X2 or record the decision behind them.

## 7. Blockers and dependencies

Only #79 remains open. #74 and #61 are closed.

| Issue | Owner | What it blocks here |
|---|---|---|
| #79 Dashboard scenario difference layers and comparison panel | Doga Musluoglu | Screenshots of M1, M6, M11, M13, the robust and station-dependent labels, and the difference toggle. PR #92 was closed without merging. |

**Resolved dependencies.**
- #74 closed on 29 November 2026 when PR #100 merged `docs/technical_report.md`. Rerun section 6 against the merged report.
- #61 closed on 29 November 2026. Rerun M10, M11 and M12 for the expansion scenarios to confirm whether they are now computable.

## 8. Known issues

| # | Issue | Effect |
|---|---|---|
| K1 | **The station candidate fixture is typed by hand** (`scripts/generate_fixtures.py`) and does not match what the stations module selects. See PR #98 (traceability report). | `population_only` M1 is 1,090 with the fixture and 1,340 with the module (section 6, X1). The fixture scores (0.95, 0.52) also differ from the module's (1.000, 0.905). |
| K2 | **Fixture problem 1: both expansion scenarios propose the same two cells**, only in a different order. | M1, M2 and M3 are identical for `lane_aware` and `population_only`, so the fixtures cannot show the station-level difference between the strategies. |
| K3 | **Fixture problem 2: the `routes` fixture holds only new-station trips** for `lane_aware` (95) and `population_only` (140), against 625 for `baseline`. | M11 as specified is negative (-0.486 and -0.445 trips per person) and is marked not meaningful. Section 3 shows the side-note reading and the D10 expectation next to it. |
| K4 | **`trip_matrix` and `routes` fixtures disagree.** The baseline trip matrix totals 137.75 trips; the baseline routes total 625 and cover only 4 of the 20 station pairs. | M10 (from `trip_matrix`) and the trips behind M11 (from `routes`) are on different scales. Real routes built from the real trip matrix will not have this gap. |
| K5 | **Dashboard: the map does not draw when proposed stations are shown.** The proposed-station marker uses the `leaflet-dvf` 0.3.0 plugin, which fails with Leaflet 1.9.4 (loaded by folium 1.0.0) with "this._renderer._setPath is not a function". | On develop `c6930b3`, the `lane_aware` and `population_only` maps, both the main map and the comparison maps, stay empty whenever "Proposed stations" is on. Screens 03a, 03b and 04 were taken with it off. I observed this in headless Edge, and the error comes from the plugin itself. I have not checked it in other browsers. Reported for #79. |
| K6 | **Makefile targets use `.venv/bin/python`**, a macOS and Linux path. | On Windows, `make` targets do not run as written. The Windows commands in section 1 call `.venv\Scripts\python.exe` directly. |

## References

- Metrics specification: `docs/evaluation_metrics.md` (issue #18)
- Demo storyboard: `docs/demo_storyboard.md` (issue #34)
- Scenario comparison requirements: `docs/scenario_comparison_requirements.md` (issue #34)
- Technical design: `bubi-technical-design.md`, sections 7.3 and 9
- Scenario comparison view: `src/bubi/scenarios/runner.py` (issue #73, PR #85)
- Metrics script and test: `scripts/compute_evaluation_metrics.py`, `tests/test_evaluation_metrics.py`
