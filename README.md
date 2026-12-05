# Cycle Next

*Bike-lane and station recommendations for Budapest.*

## Brief project description

Cycle Next is an interactive decision-support tool for MOL Bubi and BKK, Budapest's bike-sharing system. It combines station locations, the OpenStreetMap street network and a population raster to rank the road directions that carry bicycle demand but have no dedicated bike lane, and to propose sites for new docking stations. It is a student project from the Data Science Club at ELTE, prepared for review with BKK Zrt., Budapest's transport authority.

---

## Team

| Name | Contributions |
| :--- | :--- |
| Ismail Oguz Karaduman | Led the project; set the plan and architecture; managed the workflow and reviewed pull requests; contributed to the dashboard features, population and network; wrote the documentation |
| Matyas Zemen | Prototyped the Budapest street and walking graph from map data |
| Saidul Islam Nayan | Built the demand model, the station and corridor scoring, and the scenario comparison |
| Gulzina Karimova | Wrote the technical and quality reports; added data quality checks, catchment analysis and the data dictionary |
| Aizirek Muradylova | Defined the evaluation metrics; wrote the evaluation and traceability reports; planned the demo |
| Nehir Percin | Built the station data import and the pipeline; chose the elevation source; implemented the observed-route converter and wrote the map-matching plan |
| Robbinson Barros | Built the routing engine with slope handling and lane preference; added station snapping and performance benchmarks |
| Mina Soydal | Built route volumes, gap detection and merging into corridors and corridor ranking; added the corridor test suite |
| Doga Musluoglu | Built the dashboard: wireframe, Budapest map, route-volume layer and data exports |
| Amina Tynybekova | Built the station candidate selection and the scenario runner; ran the sensitivity analysis |

---

## The Problem Behind the Project

Planning the next steps for Budapest's cycling network is a task involving many data points, such as population density, topography, existing infrastructure and potential cycling demand. Bringing all these factors together to identify where new infrastructure would be most beneficial makes future planning a tedious task when done manually.

A new bike-lane decision involves considering the slope of the proposed route, its connection to the existing cycling network and whether people are likely to use it. The latter is the hard part of the equation, as it means taking population density, topography and existing infrastructure into consideration to estimate cycling demand and identify suitable routes. 

In addition, deciding on a new station has to account whether people would actually use it. For this, we have to account for the population density, bike-lane connection and existing infrastructure.

In the end, we aim to answer the following questions:

- Which road directions have the highest estimated bicycle demand but lack dedicated cycling infrastructure?
- Which underserved areas have enough nearby residents and a suitable connection to the existing cycling network to justify a new bike-share station?

Answering these questions means bringing together station data, an OpenStreetMap graph, elevation data and a population raster into one validated pipeline, then putting the results on a map that transport planners can explore and evaluate.

---

## Challenges

Some challenges involved in this project include:

- No historical BKK trip list and no GPS traces, so demand and routes are synthesized from population density and elevation
- OpenStreetMap bike-lane tags that mix side keys, `:lanes` lists, contraflow exceptions and separately mapped cycleways
- A 744,298-edge network, which makes routing, caching and parallel runs the performance bottleneck
- Slope-aware routing, which needs grades per directed edge and a fix for bridges and tunnels
- Population aggregation to H3 cells without losing totals at cell boundaries
- Straight-line distance standing in for walking distance, so coverage stays a documented lower bound
- Three scenarios that must stay comparable, and a ranking that must not flip when input rows are reordered

---

## What it delivers

- A ranked set of bike-lane corridors, judged per direction rather than per street
- A ranked set of station candidates outside the walking coverage of existing stations
- A three-scenario comparison that separates corridors holding up under every station set from those that depend on one
- An interactive dashboard with GeoJSON and CSV exports, so the ranking can be inspected
- A reproducible pipeline where every table between stages is validated against a frozen schema

What it delivers is a transparent method demonstration for faculty and BKK reviewers.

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

Raw inputs are not in git because of size and licensing. Download them from the [shared Drive folder](https://drive.google.com/drive/folders/1zaJCPj-k_v3IR585-HpXSH_U4XgkSwRO?usp=sharing) and restore the frozen Futár snapshot and the WorldPop raster as described in [docs/reference/ingestion_notes.md](docs/reference/ingestion_notes.md); the network build additionally needs `osmium` and the Geofabrik PBF extract. Individual pieces run through `make scenarios`, `make routes` and `make traceability-report`.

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

### Feedback and next steps
- **Connectivity with existing stations**: For the station-selection phase, proximity to existing stations can be considered as a factor to keep connectivity with the existing stations so proposed stations extend the network instead of being isolated.
- **Transport hubs**: Taking high-travel areas like train and bus stations into consideration might improve station placement and the demand model of the project.
>We thank Dr. Tamás Kozsik, Dean of the Faculty of Informatics, for these insightful suggestions.

### Current reports

- [Evaluation report](docs/reports/evaluation_report.md): metrics with reproduction commands and the evidence pack
- [Technical report](docs/reports/technical_report.md) and [quality report](docs/reports/quality_report_final.md)
- [Technical design document](bubi-technical-design.md): method, decisions and data contract
