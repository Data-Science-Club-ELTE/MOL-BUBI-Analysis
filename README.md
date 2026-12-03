# MOL Bubi Bike-Lane & Station Recommendation Tool

## Brief project description

MOL Bubi is Budapest's bike-sharing system. This project builds an interactive decision-support tool that combines MOL Bubi station locations, the OpenStreetMap street network and a population raster to rank the road directions that carry bicycle demand but have no dedicated bike lane, and to propose sites for new docking stations. The student team behind it works in the Data Science Club at ELTE, and the results are prepared for review with BKK Zrt., Budapest's transport authority.

## Team

|                    | Responsibilities                                                                                                                                                                                                                                                     |
| :----------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ismail Oguz Karaduman | Project leader: scope and architecture, the frozen seven-table data contract, CI, the per-direction bike-lane rule and its 75-case test suite, the frozen Budapest network and grades, the population source and H3 aggregation, the dashboard scenario layers, and review of the team's pull requests. |
| Matyas Zemen       | OpenStreetMap network exploration and graph-building prototype for the Budapest street and walking graphs.                                                                                                                                                           |
| Saidul Islam Nayan | Gravity demand model and beta calibration, the lane-connectivity definition, the corridor continuity factor, and the three-scenario comparison view with its comparability check.                                                                                     |
| Gulzina Karimova   | Data profiling quality checks, station catchment analysis, the technical report and final quality report, and contributions to the data dictionary and source inventory.                                                                                              |
| Aizirek Muradylova | Evaluation metrics specification, demo storyboard and scenario-comparison requirements, the traceability report generator, the evaluation report with its evidence pack, and the profiling design decisions.                                                          |
| Nehir Percin       | Futár station ingestion, the GPS trace converter to observed routes, pipeline orchestration and reproducibility checks, the DEM source decision, the map-matching plan, truthful pipeline stage statuses, and the BKK data terms note.                                 |
| Robbinson Barros   | The routing engine with slope penalty and caching, station snapping and unroutable-pair reporting, robustness tests and missing-grade reporting, lane preference for small detours, and the routing performance benchmark.                                              |
| Mina Soydal        | Per-direction route volumes, gap detection and edge scoring, corridor merging, deterministic ranking with the continuity factor, and the corridor test suite that guards CI.                                                                                          |
| Doga Musluoglu     | Dashboard wireframe and Budapest baseline map, the route-volume layer, and GeoJSON and CSV exports with blocked-state handling.                                                                                                                                      |
| Amina Tynybekova   | The scenario runner over the three station sets, station candidates built from the real tables, and the station selection sensitivity sweep.                                                                                                                         |

## The *Problem* behind the project

Budapest's cycling network has grown one street at a time, and the question of where the next bike lane or docking station will do the most good is usually answered by anecdote or by counting the riders who already have a lane, which misses the roads people avoid. MOL Bubi gives a fixed set of stations and, in principle, a record of where trips start and end, but a bike lane only helps in the direction it runs, and cycling comfort depends on slope and on whether a lane connects to anything. The project therefore asks a concrete question: which road directions carry the most bicycle demand while offering no dedicated lane, and which unserved areas have both enough residents and a reachable lane connection to justify a new station? Answering it means joining a station snapshot, an OpenStreetMap street graph, elevation and a population raster into one validated pipeline, and presenting the ranking on a map a transport planner can interrogate.

## Challenges

The hardest constraint is data: BKK Futár publishes live station locations but no historical trip list, and no GPS traces were available, so demand and routes are generated by a gravity model and an in-house router and are labelled as an algorithm demonstration rather than evidence of real cycling. Judging bike-lane coverage per direction turns on OpenStreetMap tagging, which mixes side keys, `:lanes` lists, contraflow exceptions and separately mapped cycleways, so the rule needs a documented precedence order and a test suite built from the OSM wiki examples. The network is large (744,298 directed edges after the freeze), which makes routing, caching and parallel execution a performance problem, and floating-point summation order can flip a tie in the ranking unless scoring is made order-independent. Elevation adds a second data source, because the router prefers flat and downhill roads and needs a grade per directed edge, including bridges and tunnels where the terrain surface is wrong. The population raster has to be aggregated to H3 cells without losing totals at cell boundaries, and straight-line distance still stands in for walking distance, so coverage claims stay a documented lower bound. The three scenarios must also remain comparable, which means a shared seed, station count, spacing and gravity parameters, plus a check that fails when they differ.

## Expectations

The project is expected to deliver four things: a ranked set of bike-lane corridors judged per direction, a ranked set of station candidates outside existing walking coverage, a three-scenario comparison that separates corridors holding up under every station set from those that depend on one, and an interactive dashboard with exported GeoJSON and CSV so the reasoning can be inspected. A reproducible pipeline sits underneath, where every table passed between stages is validated against a frozen Pandera schema, so a result can be traced back to the code and inputs that produced it. The honest expectation is a transparent method demonstration for faculty and BKK reviewers rather than a construction-ready plan: legal and land-use feasibility, traffic and construction cost are explicitly out of scope.

## Tools & Technologies

The pipeline is written in Python 3.10 and installed with `uv`. Data work uses `pandas`, `GeoPandas`, `Shapely`, `NetworkX`, `OSMnx` and `H3`, with `rasterio` and GDAL for the elevation and population rasters, and `osmium` for clipping the OpenStreetMap extract. Contracts are enforced with `Pandera`, the dashboard uses `Streamlit` with `Folium` and Leaflet, and the test and quality tooling is `pytest`, `ruff` and GitHub Actions.

## How to run the Project

The project targets Python 3.10 and uses `uv` for the environment: `make install` creates `.venv` and installs the package with its dev extras, while `make test` runs the suite and `make lint` runs ruff. `make run-pipeline` executes the ten pipeline stages in order and writes the contract tables to `data/processed/`, validating each table before the next stage reads it; a stage waiting on unbuilt input reports `BLOCKED` with the owning issue instead of failing silently. Raw inputs are not in git because of size and licensing, so restore the frozen Futár snapshot and the WorldPop raster as described in [docs/reference/ingestion_notes.md](docs/reference/ingestion_notes.md), and note that the network build needs `osmium` plus the Geofabrik PBF extract. `make dashboard` opens the Streamlit map, and `make scenarios`, `make routes` and `make traceability-report` run individual pieces.

```bash
git clone https://github.com/Data-Science-Club-ELTE/MOL-BUBI-Analysis.git
cd MOL-BUBI-Analysis
make install
make test
make run-pipeline
make dashboard
```

## Results

On the real Budapest inputs the pipeline now produces the frozen contract tables end to end: 704 fixed MOL Bubi stations from the frozen Futár snapshot, 8,155 H3 resolution-9 population cells from WorldPop, and 744,298 directed edges from the 2026-11-21 OpenStreetMap extract, of which 4.1% carry a dedicated bike lane. Demand and routes are generated for the three station scenarios (`baseline`, `lane_aware` and `population_only`), and the corridor and station rankings are compared in one view that labels each corridor as robust or station-dependent. The dashboard draws lanes per direction, ranked corridors, station candidates and the scenario comparison, and exports the visible layers. Because trips and routes are synthetic, the corridor ranking demonstrates the method; the station recommendations rest on real stations, real lane tags and real population. Current reports, including the evaluation report and the technical and quality reports, live in [docs/reports/](docs/reports/), and the full method is in the [technical design document](bubi-technical-design.md).
