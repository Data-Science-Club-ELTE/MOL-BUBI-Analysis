# Module: Interactive Dashboard (`src/bubi/dashboard`)

**Owner**: CS 4  
**Collaborators**: BA / Data Analysis (Visual story & user testing), Geoinformatics MSc (Map layers)

---

## 1. Objective

1. Build an interactive Streamlit application with Folium maps.
2. Provide layer toggles:
   - Existing stations (BKK Futár snapshot).
   - Proposed expansion stations (`lane_aware` and `population_only`).
   - Bike-lane directions (green = dedicated lane); directions without a lane are not drawn.
   - High-priority recommended corridors highlighted in bold red/amber.
3. Provide scenario switcher (`baseline`, `lane_aware`, `population_only`).
4. Display summary metrics (demand, served population, corridor km).
5. Enable export of GeoJSON and CSV files for decision-makers.
6. Show the required data attribution below the map (`DATA_ATTRIBUTION` in `app.py`): "Data source: BKK Zrt., CC BY 4.0" for station data, "© OpenStreetMap contributors" (ODbL) for the street network, and "Population: WorldPop R2025A v1 (ODbL)". See `docs/reference/source_inventory.md`.

---

## 2. Data Contracts

The dashboard consumes pre-computed Parquet tables from `data/processed/`. Any table the pipeline has not produced yet is read from `tests/fixtures/` instead:
- `stations.parquet` (`StationsSchema`)
- `edges.parquet` (`EdgesSchema`)
- `station_candidates.parquet` (`StationCandidatesSchema`)
- `corridors.parquet` (`CorridorsSchema`)
- `edge_scores.parquet` (`EdgeScoresSchema`)

---

## 3. How to Develop Independently

The dashboard works immediately out of the box using `tests/fixtures/`:

1. Launch local dev server:
   ```bash
   make dashboard
   # or
   streamlit run src/bubi/dashboard/app.py
   ```
2. Modify UI layout, tooltips, popups, and color maps in `src/bubi/dashboard/app.py`.
3. Test exporting CSV and GeoJSON files.

---

## 4. Week 1 Skeleton

| File | Purpose |
|---|---|
| `WIREFRAME.md`, `wireframe.svg` | Layout plan, numbered areas and the review feedback log |
| `data.py` | Loads and validates every contract table; turns missing, invalid or unreadable files into a `DashboardDataError` with a plain-language message |
| `app.py` | Streamlit page following the wireframe: scenario selector, basemap choice, layer toggles, run parameters, metrics, full-width map, detail panel under the map, one small map per scenario, tables and CSV export |

**Data source.** Each table is read from `data/processed/<table>.parquet` if it exists, otherwise
from `tests/fixtures/sample_<table>.parquet`. The processed `routes`, `edge_scores`, `corridors`
and `trip_matrix` tables hold all three scenarios after the `scenarios` stage. Every table read
from test data is listed in the notes under the map, and the data-mode badge says "pipeline
outputs + sample fixtures" when the two are mixed. Set `BUBI_DATA_DIR=/some/folder` to read every
table from one folder instead (the tests use this).

**Error handling.** If `stations` or `edges` is missing or invalid, the app shows a red error box
naming the table and file and stops. If an optional table (`population`, `station_candidates`,
`edge_scores`, `corridors`, `routes`) is missing or invalid, the app shows a warning and switches
off the layers that use it.

**Basemap.** OpenStreetMap by default. The sidebar also offers Esri's light grey canvas, which
makes the lane colours easier to read on a projector. Neither needs an API key (CartoDB basemaps now
do).

**Proposed stations.** Only candidates with a `rank` are drawn and counted; candidates with an
empty rank were not selected.

**Tests.** `tests/test_dashboard.py` covers loading, error messages and a headless run of the app
for every scenario (`make test`).

---

## 5. Week 2: Baseline Map for All of Budapest

The main map opens zoomed to every station and street, and draws only the directions that have a
dedicated bike lane.

### How the street layer is drawn

| What | How |
|---|---|
| One layer | `lane_status_geojson()` turns the `edges` table into one GeoJSON FeatureCollection with one MultiLineString feature, `{"lane": "yes"}`, holding only directions with a dedicated lane. `LaneStatusLayer` adds it to the map as a single `L.geoJson` layer. Week 1 drew one Folium `PolyLine` per edge. |
| Per direction | Each directed edge with a dedicated lane is shifted 4 m to the right of travel (`shift_right()`), so a two-way street with lanes on both sides shows two lines. Directions without a lane are not drawn. |
| Colours | A JavaScript style function picks the colour in the browser, so the page carries no per-edge style data. |
| Size | Geometries are simplified to 1 m and coordinates rounded to 5 decimals (about 1 m). |
| Drawing | The map uses Leaflet's canvas renderer (`prefer_canvas=True`). The street layer ignores the mouse; checking every line on each mouse move makes the map lag. |
| Caching | The layer is built once per data version (`st.cache_resource`) and reused on every rerun. |
| Direction arrows | `DirectionArrows` puts one white arrowhead in the middle of every lane edge and every corridor edge, pointing along travel. Corridor arrowheads are as wide as the corridor stroke (7 px), lane ones as wide as the lane stroke (4 px). The arrowhead is as wide as the lane's stroke, so it sits inside the line; an edge shorter than the glyph on screen gets none, which keeps the city view from turning white. It is drawn on the map's own canvas right after the street layer, so corridors and station markers paint on top of it. The glyph set is rebuilt on zoom only, never on pan, and the layer reads the coordinates already on the page, so the payload does not grow with the network (the script adds 3 KB). |

Existing stations are also one GeoJSON layer instead of one marker each. Hovering a station still
shows its name and ID. Clicking the map does not rerun the app.

Station markers shrink as the map is zoomed out, so Budapest's 704 dots do not cover the network
at city scale. The radius ramps from 2 px at zoom 11 to 6 px at zoom 15 and stays there
(`STATION_MIN_RADIUS`, `STATION_RADIUS`, `STATION_SMALL_ZOOM`, `STATION_FULL_ZOOM`), the white
border thins with the dot, and the size is recomputed on zoom only, never on pan. Proposed-station
markers keep their fixed 8 px radius.

### Legend

A legend in the bottom-right corner of the map lists only the layers that are switched on. Its
"Bike lane in this direction" row shows a lane bar with the white arrowhead, and the note under it
explains that each direction of a street is drawn on its own side.

### Proposed stations

Proposed-station markers sit on the centre of their H3 cell (`h3.cell_to_latlng`).

### Population cells

Each H3 cell is drawn as one orange polygon whose fill and outline opacity are linear in its
population: a cell with nobody in it is not drawn at all, and the city's densest cell reaches 0.9
opacity (`POPULATION_MAX_OPACITY`). Hovering a drawn cell shows its population.

### Scenario comparison maps

The three small maps leave out the street layer, the route volume and the population cells. The
street network and population are identical in every scenario; all three layers are drawn once per
page instead of four times to keep the page fast. They still show stations, proposed stations and
corridors. Each small map also leaves out the legend rows the main map already shows, and drops its
legend entirely when no row is left, so the small maps have more room for the map itself.

### Load time

The main map shows a caption with the number of street edges and the server time to prepare the
map. To time the server-side steps without opening the app:

```bash
make measure-dashboard                                                   # synthetic network, 200,000 edges
make measure-dashboard MEASURE_ARGS="--edges data/processed/edges.parquet"   # real network, once merged
```

The real Budapest network was not in the repository yet, so the numbers below come from a
synthetic network spread over Budapest (`synthetic_edges()` in the script) and the 704 real
stations in `data/processed/stations.parquet`. They were taken on a 2-CPU cloud machine with
headless Chromium and no map tiles. A laptop is likely faster.

| Directed edges | Build street layer (once) | Page size | Browser: first open | Browser: later opens |
|---:|---:|---:|---:|---:|
| 100,000 | 1.2 s | 7.8 MB | 8.6 s | 4.7–5.0 s |
| 200,000 | 2.4 s | 15.5 MB | 13.7 s | 7.2–7.5 s |
| 300,000 | 3.5 s | 23.3 MB | 17.6 s | 10.3–11.3 s |

"Browser" is the time from opening the page until the main map is drawn. The first open after
starting the app includes loading the tables and building the street layer. On reruns (changing a
setting) the server prepares the map in about 0.02 s.

For comparison, week 1's one-line-per-edge map took 15.6 s on the server and produced an 18.6 MB
page for only 20,000 edges.

### Known limits

- The street layer has no hover tooltip; the legend explains the colours. Corridors keep their
  tooltips with edge ID, rank and score.
- Corridors and population cells are still drawn one object each. That is fine for the top
  corridors, but the population layer may need the same treatment at city scale. Routes are
  handled in week 3 (section 6).
- Direction arrows live in screen space, so they follow the browser view rather than the data: they
  are not part of the GeoJSON exports, and during a zoom gesture the glyphs scale with the old view
  until the zoom ends and they are redrawn.
- Lane status mirrors the OSM tags. Missing or stale tags can hide a lane or claim one that is not
  there, so check every suggested new lane against recent satellite imagery and a site visit before
  it enters a plan.

---

## 6. Week 3: Route Volume Layer

Switch on **Synthetic routes** in the sidebar to see how many trips use each street, in each
direction. The layer reads `routes` and `edges` and shows the active scenario.

### What the layer shows

| What | How |
|---|---|
| Volume | Trips per directed edge from `calculate_edge_route_volumes()` in `bubi.corridors.scoring`, so the map and corridor scoring count the same way: a route that uses an edge twice counts once. |
| Colour and width | Volumes are ranked onto one continuous violet scale: the lightest purple for the fewest trips, the darkest for the most, and the lines widen from 2.5 to 7.5 px over the same scale. The legend shows a gradient bar with the lowest and highest volume. |
| Direction | Each direction is drawn 10 m to the right of travel, outside the 4 m lane lines, so `u-v-key` and `v-u-key` appear side by side and neither hides the lane colour. The legend states the convention. |
| Tooltip | Hovering an edge shows the data label, edge ID, direction (`node u → v` and an eight-point compass heading), trip count, and whether that direction has a bike lane. |
| Data label | When every route is `synthetic`, the tooltip and the legend say "Synthetic demo data (D5): not observed cycling". Observed or mixed routes are labelled as such. |
| Toggle | The layer is built once per scenario and data version (`st.cache_resource`), so switching it off and on or changing scenario back does not rebuild it. |

Only edges with at least one trip are drawn. The scenario comparison maps leave the layer out to
keep the page fast, as they do for the street network and population cells.

If the `routes` table cannot be counted (for example a negative `trip_count`), the layer is left
out and a note under the map gives the reason. Route edges that are missing from `edges` are
counted in a note too.

### Page format

The layer is sent to the browser as compact JSON with one array per field (`id`, `volume`,
`heading`, `lane`, `step`, `coords`) and drawn by `RouteVolumeLayer`. Tooltip text is built only
when an edge is hovered. On a city-sized network this page is about a third of the size of GeoJSON
with per-edge properties (35.9 MB instead of 76.9 MB at 200,000 edges with routes).

### Load time

The real Budapest network and routes are not in the repository yet. These numbers use the
synthetic network from section 5 plus 20,000 synthetic routes of 50 random edges each
(`synthetic_routes()` in the script). That touches almost every edge, so it is close to a worst case
for this layer.

```bash
make measure-dashboard MEASURE_ARGS="--n-routes 20000"
make measure-dashboard MEASURE_ARGS="--n-edges 300000 --n-routes 20000"
```

Taken on a laptop (AMD Ryzen 7 8845HS). "Browser" is the time from opening the page in headless
Firefox until the first frame after the map script has run, with the street layer and stations
also on. A page with only the fixtures takes about 1.0 s on the same measure, mostly loading
Leaflet and the other scripts.

| Directed edges | Edges with trips | Build route layer (once) | Page size, lanes + routes | Browser |
|---:|---:|---:|---:|---:|
| 100,000 | 99,997 | 1.6 s | 18.1 MB | 4.0–4.1 s |
| 200,000 | 198,687 | 2.8 s | 35.9 MB | 6.4–6.6 s |
| 300,000 | 289,331 | 3.9 s | 53.0 MB | not measured |

With only the street layer, the 200,000-edge page takes 3.1–3.3 s on the same measure, so the route
layer adds about 3.3 s at that size. Hover response on a city-sized layer has not been measured;
check it in a browser once the real network is merged.

---

## 7. Week 4: Exports & Blocked-State Handling

### GeoJSON and CSV exports

The sidebar (**Exports**) and table tabs provide CSV and RFC 7946 GeoJSON exports for the active
scenario (`corridors_<scenario>.csv`, `corridors_<scenario>.geojson`,
`station_candidates_<scenario>.csv`, `station_candidates_<scenario>.geojson`) and a button to save
them under `outputs/exports/`.

- **Schema checks:** `corridors` exports validate against `CorridorsSchema` and
  `station_candidates` exports validate against `StationCandidatesSchema` before serialization.
- **Plain external format:** CSV files serialize `edge_ids` as JSON arrays and open in pandas,
  Excel, or LibreOffice. GeoJSON files hold a standard `FeatureCollection` (corridors as
  `LineString`/`MultiLineString` geometries from `edges`, station candidates as `Point` geometries
  at H3 cell centres) and open in QGIS, geojson.io, or GeoPandas.
- **Preserved labels:** Every CSV row and every GeoJSON feature (plus `FeatureCollection.metadata`)
  carries `demo_notice` and `synthetic_label` so D5 synthetic-data notices survive outside the app.

### Blocked-state handling

When an optional table (`population`, `station_candidates`, `edge_scores`, `corridors`, `routes`) is
missing or fails validation, `load_dashboard_data()` records the problem in `data.table_errors` and
names both the table file (for example `corridors.parquet`) and the owning issue (`#37` for
`corridors`, `#39` for `station_candidates`, `#21` for `edge_scores`, `#31 / #36` for `routes`,
`#23` for `population`). Enabled map layers, the sidebar Exports panel, and the table tabs show that
message instead of failing silently with an empty layer.

### Full Budapest extent load time

Measured on 2026-11-28 against the real frozen Budapest street network in
`data/processed/edges.parquet` (744,298 directed edges) and `data/processed/stations.parquet` (704
stations) with `make measure-dashboard MEASURE_ARGS="--edges data/processed/edges.parquet"`:

| Step | Measured time / size |
|---|---:|
| Validate `edges` (`EdgesSchema`) | 0.06 s |
| Build lane-status GeoJSON | 2.96 s |
| Build Folium map | 0.02 s |
| Render map to HTML | 0.01 s |
| Rendered page size | 31.1 MB |

A cold headless Streamlit startup (`AppTest`) from `data/processed/` (using `edges.parquet`,
`stations.parquet`, `population.parquet`, and fixture fallbacks for the unproduced downstream tables)
completes in 5.36 s with zero errors.

---

## 8. Week 5: Scenario Difference Layers and Comparison Panel

Turn on **Show difference vs baseline** in the sidebar to compare an expansion scenario with
`baseline`. The option is disabled on `baseline` because there is no difference to show.

### One state object

`build_scenario_summary()` in `comparison.py` reads the loaded tables once and returns one
`ScenarioSummary` holding the comparison view, every robust/station-dependent label, the newly
served population cells, the corridors absent from the baseline top-k and the comparison table.
The page caches it per data version and per walk-coverage distance. Switching scenario only selects
a key from that object, so the map, panel and table cannot show layers from different scenarios.

Corridors are matched across scenarios by directed edge ID, never by `corridor_id`, because
corridor IDs restart in every scenario.

### Difference layers

| What | How |
|---|---|
| New corridors | When the difference toggle is on, the main map draws only the top-k corridors of the active scenario whose edges are not all in the baseline top-k, in pink. The layer name and a caption under the map state the count. |
| New proposed stations | Proposed-station markers change colour and their tooltip prefix changes to "new: proposed". |
| Robust labels | Every corridor tooltip carries its `robust` or `station_dependent` label. The Top corridors tab adds a `robustness` column. |
| Scenario maps | When the difference toggle is on, the three small maps colour corridors blue and solid for robust, orange and dashed for station-dependent. |
| Difference count | The metrics bar, the new-corridors legend, the caption under the map and the comparison table all show how many corridors differ from baseline. |

### Comparison table

The panel shows one row per scenario with absolute counts and per-person numbers side by side:

| Column | Meaning |
|---|---|
| proposed stations, corridors | Selected candidates and corridors in the scenario. |
| new corridors vs baseline | Top-k corridors whose edges are not all in the baseline top-k. |
| corridor km | Kilometres of top-k corridor edges that still have no dedicated lane. |
| synthetic trips | Synthetic demand in the scenario (D5). |
| newly served people (M1) | Residents within the walk-coverage distance of a proposed station and outside the existing station catchment, measured straight-line in EPSG:23700 (D15). |
| demand per newly served person (M11) | Synthetic trip change against baseline divided by M1. A dash on baseline, where the ratio is undefined. |
| newly served per corridor km (M6) | M1 divided by corridor km. A dash when either is zero. |
| robust top-k edge share (M13) | Share of the scenario's top-k edges that are robust across all three scenarios. |

### Load time

Each small scenario map is timed while it is built, and the comparison panel states that time per
scenario (for example `lane_aware: 0.01 s`). On 2026-12-01 the fixture-scale data took about
0.30 s to build the shared summary and 0.01 s or less per scenario map on a laptop. The full
Budapest network needs its own measurement once `corridors` and `edge_scores` are produced by the
pipeline; the existing measurements in section 4 cover the street layer.

### Demo notice

The top-right notice always states that results are synthetic (D5). It also names the data source:
"fixture-scale sample data" when any table comes from `tests/fixtures/`, "pipeline outputs" when
all tables are pipeline output, or a mix of the two. Issue #15 (frozen Budapest edges) merged on
2026-11-22, so the notice no longer says "until #15 merges"; it describes what the app actually
loaded.
