# MOL Bubi Bike-Lane & Station Recommendation Tool

## Brief project description

MOL Bubi is Budapest's bike-sharing system. This project builds an interactive map that combines station locations, the OpenStreetMap street network and a population raster to rank the road directions with bicycle demand but no dedicated bike lane, and to propose sites for new docking stations. It is a student project from the Data Science Club at ELTE, prepared for review with BKK Zrt., Budapest's transport authority.

---

## Team

| Name | Expected responsibilities |
| :--- | :--- |
| Ismail Oguz Karaduman | Project lead; scope, architecture and the frozen data contract; CI; bike-lane tagging rule; frozen network; population aggregation; PR review |
| Matyas Zemen | OpenStreetMap street and walking graph prototypes |
| Saidul Islam Nayan | Gravity demand model and beta calibration; lane connectivity; corridor continuity; scenario comparison |
| Gulzina Karimova | Profiling quality checks; station catchment analysis; technical and quality reports |
| Aizirek Muradylova | Evaluation metrics; demo storyboard; traceability report; evaluation report and evidence pack |
| Nehir Percin | Futár station ingestion; observed-route converter; pipeline stages and reproducibility; DEM and map-matching plans |
| Robbinson Barros | Routing engine with slope penalty and caching; station snapping; routing tests and performance benchmark |
| Mina Soydal | Route volumes; gap detection and edge scoring; corridor merging and ranking; corridor CI suite |
| Doga Musluoglu | Dashboard map, route-volume layer, comparison panel; GeoJSON and CSV exports |
| Amina Tynybekova | Scenario runner; station candidates from real tables; station selection sensitivity sweep |

---

## The *Problem* behind the project

Budapest's cycling network grew one street at a time, so where the next bike lane or docking station does the most good is usually decided by anecdote or by counting riders who already have a lane. A bike lane only helps in the direction it runs, and its value depends on slope and on whether it connects to anything. MOL Bubi supplies a fixed set of stations and a record of where trips start and end, which makes those missing connections measurable:

- Which road directions carry the most bicycle demand while offering no dedicated lane?
- Which unserved areas have both enough residents and a reachable lane connection to justify a new station?

Answering that means joining a station snapshot, an OpenStreetMap graph, elevation and a population raster into one validated pipeline, then putting the ranking on a map a transport planner can interrogate.

---

## Challenges

Some challenges involved in this project include:

- No historical BKK trip list and no GPS traces, so demand and routes are synthetic and labelled as a demonstration
- OpenStreetMap bike-lane tags that mix side keys, `:lanes` lists, contraflow exceptions and separately mapped cycleways
- A 744,298-edge network, which makes routing, caching and parallel runs the performance bottleneck
- Slope-aware routing, which needs grades per directed edge and a fix for bridges and tunnels
- Population aggregation to H3 cells without losing totals at cell boundaries
- Straight-line distance standing in for walking distance, so coverage stays a documented lower bound
- Three scenarios that must stay comparable, and a ranking that must not flip when input rows are reordered

---

## Expectations

The project is expected to deliver:

- A ranked set of bike-lane corridors, judged per direction rather than per street
- A ranked set of station candidates outside the walking coverage of existing stations
- A three-scenario comparison that separates corridors holding up under every station set from those that depend on one
- An interactive dashboard with GeoJSON and CSV exports, so the ranking can be inspected
- A reproducible pipeline where every table between stages is validated against a frozen schema

The honest expectation is a transparent method demonstration for faculty and BKK reviewers. Legal and land-use feasibility, traffic and construction cost are out of scope.

---

## Tools & Technologies

The project uses the following tools and technologies:

- **Language and environment:** Python 3.10, `uv`, Git and GitHub
- **Data handling:** `pandas`, `GeoPandas`, `Shapely`, `PyArrow`
- **Network and space:** `OSMnx`, `NetworkX`, `H3`, `osmium`
- **Rasters and elevation:** `rasterio`, GDAL, Copernicus GLO-30 DEM, WorldPop
- **Contracts:** `Pandera`
- **Dashboard:** `Streamlit`, `Folium`, Leaflet
- **Quality:** `pytest`, `ruff`, GitHub Actions

---

## How to run the Project

1. Clone the repository and install the environment:

   ```bash
   git clone https://github.com/Data-Science-Club-ELTE/MOL-BUBI-Analysis.git
   cd MOL-BUBI-Analysis
   make install
   ```

2. Check the environment with `make test` (pytest) and `make lint` (ruff).

3. Build the contract tables:

   ```bash
   make run-pipeline
   ```

   The ten stages run in order and write to `data/processed/`, validating each table before the next stage reads it. A stage waiting on unbuilt input reports `BLOCKED` with the owning issue instead of failing silently.

4. Open the dashboard:

   ```bash
   make dashboard
   ```

Raw inputs are not in git because of size and licensing. Restore the frozen Futár snapshot and the WorldPop raster as described in [docs/reference/ingestion_notes.md](docs/reference/ingestion_notes.md); the network build additionally needs `osmium` and the Geofabrik PBF extract. Individual pieces run through `make scenarios`, `make routes` and `make traceability-report`.

---

## Results

### System overview

- **Stations:** 704 fixed docking stations from the frozen Futár snapshot of 18 October 2026
- **Population:** 8,155 H3 resolution-9 cells from WorldPop 2026
- **Network:** 744,298 directed edges from the 21 November 2026 OpenStreetMap extract, 4.1% with a dedicated bike lane
- **Elevation:** grades for every directed edge from Copernicus GLO-30, with bridge and tunnel interpolation
- **Demand:** gravity model over three station sets (`baseline`, `lane_aware`, `population_only`)
- **Scoring:** route volume per direction, corridor continuity, and station score as population times lane connectivity

### Outputs

- Ranked corridors with volume, gap length, continuity factor and rank per scenario
- Ranked station candidates with the population newly served and the lane connection distance
- A scenario comparison view that labels each corridor as robust or station-dependent
- A Streamlit map with bike-lane coverage, route volume, top corridors, population cells and proposed stations, plus GeoJSON and CSV exports

### What we learned

- **A frozen contract is what lets ten people work at once.** Every module reads and writes the same seven tables, so no one waits for upstream code to land.
- **Coverage has to be judged per direction.** A road with a lane on one side only is still a gap on the other side, and merging the two directions hides that.
- **Ranking needs determinism.** Averaging neighbour percentiles in row order changed scores in the last digit and could flip a tie, so the percentile average is taken in value order.
- **Honest stage status beats a broken pipeline.** A stage that waits on unbuilt input reports `BLOCKED` with its issue, so a partially built repository is never mistaken for a finished run.

### Current reports

- [Evaluation report](docs/reports/evaluation_report.md): metrics with reproduction commands and the evidence pack
- [Technical report](docs/reports/technical_report.md) and [quality report](docs/reports/quality_report_final.md)
- [Technical design document](bubi-technical-design.md): method, decisions and data contract
