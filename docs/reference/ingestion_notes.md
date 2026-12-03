# Futar bicycle-rental snapshot: acquisition notes (Issue #5)

## 1. API access and key status
- Portal: BKK OpenData Portal (opendata.bkk.hu), section "Key management".
- Own key requested on 2026-10-18 at 18:28 (portal time) as a non-commercial student project (Data Science Club ELTE).
- The portal says a requested key can be used only after BKK approves it. BKK has since confirmed the key was approved automatically (see below).
- The key worked about 6 minutes after the request (first snapshot at 18:34 local time, 16:34 UTC).
- Key check on the same endpoint (2026-10-18): no key -> HTTP 401, wrong key -> HTTP 401, own key -> HTTP 200. So the endpoint does validate the key.
- On 2026-10-26 the key owner emailed BKK to ask when the approval will arrive.
- BKK Customer Service replied on 2026-11-04 (reference number 0038/0050538/2026):
  - The key request was approved automatically by the system; nothing further is needed and the key can be used.
  - There are no officially published rate limits. BKK may disable keys used abusively or for unintended purposes. For this project, one request every 5 seconds or less often is acceptable.
  - Data and results from the BKK OpenData API may be used freely if the source is acknowledged. The datasets are under CC BY 4.0 (use, share, process, and build into applications and research), with the attribution text "Data source: BKK Zrt., CC BY 4.0". Terms: https://opendata.bkk.hu/data-sources; licence: https://creativecommons.org/licenses/by/4.0/.
  - There is no other publicly available data source for MOL Bubi; the FUTÁR API remains the best option.
- Access status: the key is approved. New requests are allowed, at most one every 5 seconds. The station table and tests still use the saved raw file, so a fresh snapshot is only needed when the frozen snapshot is deliberately replaced.

## 2. Request
- Endpoint: `https://futar.bkk.hu/api/query/v1/ws/otp/api/where/bicycle-rental.json`
- Parameters: `version=2`, `appVersion=bubi-analysis-1.0`, `key=<hidden>`
- Access method: HTTP GET, key read from environment variable `BKK_FUTAR_API_KEY` (local `.env`, git-ignored)

## 3. First snapshot
- Retrieved at (UTC): 2026-10-18T16:34:42.759247+00:00
- Raw file: `data/raw/futar_bicycle_rental_20261018T163442Z.json` (not committed, `data/raw/` is git-ignored)
- Size: 190452 bytes
- SHA-256: `8c3fe365e1f0e59e7136edeb028f0d9f9e05a07d84c3195d6a3215278511d302`
- HTTP status: 200

## 4. Record count
- Number of records in the response: 925
- Counting method: `len(response['data']['list'])`
- All 925 records have `objectType = "station"`, unique `id` values and non-empty names.
- Breakdown by the `type` field: `virtual` 704, `bike` 144, `ebike` 77.
- Caution: not all records are fixed stations, see section 6.

## 5. Errors, missing fields, unexpected structure
- Problems reported by the script: none observed
- API status/code: OK / 200
- Top-level keys: code, currentTime, data, status, text, version
- `data` keys: class, limitExceeded, list, outOfRange, references
- Station fields seen: bikes, code, id, lat, lon, name, objectType, spaces, style, type
- `limitExceeded` is false and `outOfRange` is false, so the list does not look truncated.
- All coordinates are inside the `StationsSchema` ranges (lat 47.415-47.598, lon 18.965-19.294).

## 6. Observation: the response mixes two kinds of records
A second request about 4.5 hours later (21:08 UTC, 962 records) was compared with the first one:
- `virtual`: 704 records in both snapshots. They have real street names, small `spaces` values and a varying `bikes` count. They look like fixed stations.
- `bike` / `ebike`: 144 / 77 in the first and 170 / 88 in the second snapshot. 76 ids appear only in the second and 39 only in the first. They have `bikes = 1`, `spaces = 999`, `code = "BIKE"`, an icon named `mol-bubi-floating` and (almost always) `name` equal to the `id`. They look like individual free-floating bikes, not stations.
- Interpretation (not confirmed by BKK documentation): `virtual` = fixed stations; `bike`/`ebike` = single bikes.
- Checked by the project maintainer (oguzzkd): the `virtual` records are the real stations; the `bike`/`ebike` records have no station code, and no stations were found at the coordinates he checked. The processed table therefore contains only `virtual` records (section 8).

## 7. Sharing the raw file
- `data/raw/` is git-ignored, so the snapshot is NOT in the repo.
- Both raw snapshots and their `.meta.json` files are uploaded to the shared team Google Drive folder `MOL-BUBI_DSC/raw_futar_bicycle_rental` (the folder was created by the project maintainer for files outside GitHub).

## 8. Processed stations table
- Code: `src/bubi/ingestion/stations_table.py` (run with `python -m bubi.ingestion.stations_table <raw file>`).
- Input: the first raw snapshot, `futar_bicycle_rental_20261018T163442Z.json` (925 records).
- Stations are selected in two independent ways: `type == "virtual"` (704 records) and "style icon is not `vehicle-rental/mol-bubi-floating`" (704 records). Both selections return exactly the same records, so the table was written.
- Output: `data/processed/stations.parquet`, 704 rows, columns `station_id`, `name`, `lat`, `lon` (`StationsSchema`). `station_id` is the Futar `id` as a string; rows are sorted by `station_id`.
- Frozen snapshot (issue #19): the first snapshot, `futar_bicycle_rental_20261018T163442Z.json`. It is recorded under `stations` in `config/default_config.yaml` (`snapshot_date: "2026-10-18"`, file name and SHA-256).
- Why the first one: the processed table already came from it. The second snapshot (21:08 UTC) has the same 704 `virtual` records with identical `id`, `name`, `lat` and `lon`, so the choice does not change the table.
- `ingest_futar_stations(raw_path=...)` in `src/bubi/ingestion/futar.py` applies the same two selection rules and returns the table without writing it. Run on the frozen snapshot, it returns a table equal to the committed `data/processed/stations.parquet` (704 rows).

## 9. Security check
- [x] `.env` is ignored by git (checked with `git check-ignore -v .env`)
- [x] The key value does not appear in any repository file (checked by searching the project for it before committing)

## 10. Raw inputs, restoring them, and rebuilding the processed tables (Issue #40)

### 10.1 Where each input lives

| Input | Path in the checkout | In git? | Where the copy is kept | Used by stage |
|---|---|---|---|---|
| Frozen Futár snapshot | `data/raw/futar_bicycle_rental_20261018T163442Z.json` | No (`data/raw/` is ignored) | Drive `MOL-BUBI_DSC/raw_futar_bicycle_rental` | `stations` |
| Second Futár snapshot and both `.meta.json` files | `data/raw/` | No | Same Drive folder | None; kept as evidence (§6) |
| Processed stations table | `data/processed/stations.parquet` | Yes | The repository | Input to `candidates` and `trips` |
| Population raster | `data/raw/pop_2026_budapest_bbox.tif` (492 × 312 window of `hun_pop_2026_CN_100m_R2025A_v1.tif`; same window as the earlier `worldpop2026_density.tif`) | No (`data/raw/` is ignored) | Drive `MOL-BUBI_DSC/raw_population` | `population`; ODbL 1.0, see `docs/decisions/population_source.md` |
| OSM extract and frozen graphs | `data/raw/hungary-261121.osm.pbf`; `data/raw/budapest_osm_20261121-bike.graphml.gz` and `-walk.graphml.gz` | No (`data/raw/` is ignored) | Project Drive | `edges` (#15); freeze `budapest_osm_20261121` |
| Copernicus DEM GLO-30 tiles | `data/raw/dem/copernicus_glo30/Copernicus_DSM_COG_10_N47_00_E018_00_DEM.tif` and `...E019...` | No | Public AWS bucket; commands in `docs/decisions/dem_source.md` §6 | `edges` and `node_elevations` (#31); checked against `network.elevation_dem_tiles` |
| Copernicus water masks | `..._N47_00_E018_00_WBM.tif` and `...E019...` in the same directory | No | Same bucket, `AUXFILES/` prefix | #31; checked against `network.elevation_water_mask_tiles` |
| Real trips and GPS points | None received | No | None | Not wired into the pipeline yet; see `src/bubi/ingestion/README.md` §8 |

Git ignores `data/raw/`, `data/cache/`, `data/interim/` and `.env`. Git does **not** ignore `data/processed/`, so tables written there by the pipeline show up as untracked files until someone decides to commit them.

### 10.2 Restoring the raw inputs

1. Download `futar_bicycle_rental_20261018T163442Z.json` from the Drive folder `MOL-BUBI_DSC/raw_futar_bicycle_rental`.
2. Put it in `data/raw/` with the same file name.
3. Check it: the SHA-256 must equal `stations.snapshot_sha256` in `config/default_config.yaml`. The `stations` stage of the pipeline checks this and fails if it differs.

```bash
sha256sum data/raw/futar_bicycle_rental_20261018T163442Z.json
```

4. Download `pop_2026_budapest_bbox.tif` from the Drive folder `MOL-BUBI_DSC/raw_population` and put it in `data/raw/`. Its SHA-256 is listed in §11. The `population` stage fails and names this file if it is missing.
5. Download the two DEM tiles and the two water masks with the commands in `docs/decisions/dem_source.md` §6, into `data/raw/dem/copernicus_glo30/`. `scripts/build_network.py` checks each file against the SHA-256 values in `network.elevation_dem_tiles` and `network.elevation_water_mask_tiles`, so a truncated or different download stops the build.

### 10.3 Environment variables

| Name | Needed for | Where it is set |
|---|---|---|
| `BKK_FUTAR_API_KEY` | Fetching a **new** Futár snapshot (`python -m bubi.ingestion.futar_snapshot`, or `ingest_futar_stations` without `raw_path`) | Shell environment or the git-ignored `.env`; template in `.env.example` |

The pipeline and the reproducibility check need no environment variables. They read the saved raw files only and make no API requests, so runs are reproducible against the frozen snapshot.

### 10.4 Running the pipeline

```bash
make run-pipeline
```

To run one stage on the inputs already in `data/processed/`:

```bash
make run-pipeline PIPELINE_ARGS="--stage trips"
```

Earlier stages are skipped. A missing input that a blocked stage would produce still reports `BLOCKED` with the owning issue; any other missing input makes the stage `FAILED`.

This runs `scripts/run_pipeline.py`. The script runs these stages in order: `stations`, `population`, `edges`, `candidates`, `trips`, `routes`, `volumes`, `scores`, `corridors`, `scenarios`. Each stage validates its output against its schema through `bubi.contracts.io` before the next stage starts. Outputs go to a temporary file first and replace the real file only after validation. If the new table equals the file already on disk, the file is left untouched.

| Status | Meaning |
|---|---|
| `DONE` | The stage ran and its output validated. The detail says `written` or `unchanged`. |
| `EXISTING` | The pipeline does not build this table (its module is not implemented yet, or a separate script builds it), but a valid output file is already on disk; later stages use it. The detail names the issue or the script. |
| `BLOCKED` | The stage cannot run yet, a separately built table is not on disk, or an input comes from a blocked stage. The detail names the owning issue or the script that builds the table. |
| `FAILED` | An input is missing or invalid, or the stage raised an error. The detail names the stage and the file. The run stops and the command exits with 1. |
| `NOT_RUN` | An earlier stage failed. |

`edge_volumes.parquet` is an intermediate table, not one of the seven contract tables. It is validated against the `scenario`, `edge_id` and `volume` columns of `EdgeScoresSchema`. The `trips` stage builds the `baseline` scenario only. The final `scenarios` stage calls `run_all_scenarios`, writes the four combined contract tables to `data/processed/`, and writes the derived comparison view to `data/processed/scenario_comparison.parquet`.

#### Partial run on real data (#76)

The pipeline uses only real inputs: the frozen Futár snapshot and the WorldPop raster. Nothing from `tests/fixtures/` is read. Stages whose input is not available yet are reported as `BLOCKED` with the open issue they wait on.

Result on 2026-11-10, with both raw files restored (§10.2), run twice:

```text
stations    DONE      data/processed/stations.parquet  704 rows, unchanged
population  DONE      data/processed/population.parquet  8155 rows, unchanged
edges       BLOCKED   data/processed/edges.parquet  module not implemented yet, owned by #15
candidates  BLOCKED   data/processed/station_candidates.parquet  module not implemented yet, owned by #39
trips       DONE      data/processed/trip_matrix.parquet  126380 rows, unchanged
routes      BLOCKED   data/processed/routes.parquet  module not implemented yet, owned by #15
volumes     BLOCKED   data/processed/edge_volumes.parquet  upstream: routes (#15)
scores      BLOCKED   data/processed/edge_scores.parquet  upstream: edges (#15), volumes (via routes (#15))
corridors   BLOCKED   data/processed/corridors.parquet  upstream: edges (#15), scores (via edges (#15), volumes (via routes (#15)))
```

- `stations`, `population` and `trips` are built from real data. `population.parquet` matches the table from `make population` (§11) exactly. `trip_matrix.parquet` is the `baseline` scenario on the 704 Futár stations.
- The second run left every file unchanged.
- `routes` waits on the edges table (#15), not on its own module: route generation (#36) is merged.
- `scores` (#21) and `corridors` (#37) are implemented and wait only on their inputs.

#### Run with the frozen edges table (#94)

Since the run above, #15 produced the first real edges table. `scripts/build_network.py` built
`data/processed/edges.parquet` from the 2026-11-21 Geofabrik extract: 744,298 directed edges,
369,755 bike-graph nodes, and 4.1% of edges carrying a dedicated lane. The network build needs
`osmium` and the raw PBF (Protocolbuffer Binary Format) extract, so it stays a separate script; the
`edges` stage only validates the committed file and names that script.

Result on 2026-11-22 (commit `16b2782` plus the #94 change), with both raw files restored (§10.2),
second of two runs:

```text
stations    DONE      data/processed/stations.parquet  704 rows, unchanged
population  DONE      data/processed/population.parquet  8155 rows, unchanged
edges       EXISTING  data/processed/edges.parquet  built by scripts/build_network.py; using existing file (744298 rows)
candidates  BLOCKED   data/processed/station_candidates.parquet  module not implemented yet, owned by #39
trips       DONE      data/processed/trip_matrix.parquet  126380 rows, unchanged
routes      BLOCKED   data/processed/routes.parquet  edges have no grade yet, owned by #31
volumes     BLOCKED   data/processed/edge_volumes.parquet  upstream: routes (#31)
scores      BLOCKED   data/processed/edge_scores.parquet  upstream: volumes (via routes (#31))
corridors   BLOCKED   data/processed/corridors.parquet  upstream: scores (via volumes (via routes (#31)))
```

- No stage failed, and the second run left every file unchanged.
- On the first run `trips` reported `written`: 5,126 of the 126,380 `trip_count` values differed
  from the committed copy by at most 6.7e-16 (floating-point rounding), with the same rows and the
  same total. The committed `trip_matrix.parquet` was kept.
- `routes` now waits on per-edge grades (#31): the frozen edges table has no `grade` column yet,
  and the router's uphill penalty needs it. `scores` and `corridors` no longer wait on `edges`.

#### Run with grades (#31)

The edges table now carries `grade`, `is_bridge` and `is_tunnel`, so the `routes` stage has a real
input. The router groups pairs by origin: one Dijkstra serves every destination of a source, so the
126,380-pair build is projected at roughly 15 minutes from a 20-origin sample, instead of hours of
per-pair searches. The route build stays a separate command, `make routes` (or
`scripts/build_routes.py`), and the pipeline validates `routes.parquet` and runs its consumers.

Result on 2026-11-27, after the elevation build:

```text
stations    DONE      data/processed/stations.parquet  704 rows, unchanged
population  DONE      data/processed/population.parquet  8155 rows, unchanged
edges       EXISTING  data/processed/edges.parquet  built by scripts/build_network.py; using existing file (744298 rows)
candidates  BLOCKED   data/processed/station_candidates.parquet  module not implemented yet, owned by #39
trips       DONE      data/processed/trip_matrix.parquet  126380 rows, unchanged
routes      BLOCKED   data/processed/routes.parquet  not on disk; build it with scripts/build_routes.py
volumes     BLOCKED   data/processed/edge_volumes.parquet  upstream: routes (scripts/build_routes.py)
scores      BLOCKED   data/processed/edge_scores.parquet  upstream: volumes (via routes (scripts/build_routes.py))
corridors   BLOCKED   data/processed/corridors.parquet  upstream: scores (via volumes (via routes (scripts/build_routes.py)))
```

No stage fails, and the run leaves every existing table unchanged. Once `routes.parquet` exists,
`volumes`, `scores` and `corridors` run in the same command. On 2026-11-27 the route build took
882.3 seconds for 124,256 routed pairs, and the next pipeline run wrote 43,675 volume rows, 35,444
score rows and 4,847 corridor rows, all `DONE`.

`tests/test_run_pipeline.py` covers the same stages with a small generated raster and the sample edges and routes fixtures, and checks that a second run rewrites nothing. List cells, such as `corridors.edge_ids`, come back from Parquet as NumPy arrays, so the "unchanged" check compares them as tuples.

### 10.5 Reproducibility check

```bash
python scripts/check_reproducibility.py              # current commit, this interpreter
python scripts/check_reproducibility.py --install    # also runs `make install` in the clone
```

The script works in four steps:

1. It clones the repository into a temporary directory. Only committed files are checked.
2. It copies the frozen snapshot and the population raster from `data/raw/` into the clone (`--raw-dir` changes the source).
3. It runs `make run-pipeline` in the clone.
4. It reports `PASS`, `BLOCKED` or `FAIL` for each processed table.

A committed table that comes out different from its committed copy is a `FAIL`. The command exits with 1 if any table fails. Without `--install`, the clone runs with the current interpreter and with its own `src/` first on `PYTHONPATH`.

Result on 2026-11-10 (commit `35b4187`), the same with and without `--install`:

```text
Reproducibility per processed table:
  PASS     data/processed/stations.parquet  rebuilt identically to the committed copy
  PASS     data/processed/population.parquet  rebuilt identically to the committed copy
  BLOCKED  data/processed/edges.parquet  module not implemented yet, owned by #15
  BLOCKED  data/processed/station_candidates.parquet  module not implemented yet, owned by #39
  PASS     data/processed/trip_matrix.parquet  rebuilt identically to the committed copy
  BLOCKED  data/processed/routes.parquet  module not implemented yet, owned by #15
  BLOCKED  data/processed/edge_volumes.parquet  upstream: routes (#15)
  BLOCKED  data/processed/edge_scores.parquet  upstream: edges (#15), volumes (via routes (#15))
  BLOCKED  data/processed/corridors.parquet  upstream: edges (#15), scores (via edges (#15), volumes (via routes (#15)))
```

If a raw file is missing, the stage that reads it is reported as `FAIL` with the file name, the later tables as `FAIL` (not run), and the command exits with 1.

## 11. Population raster and table (Issue #23)

- Source: WorldPop Hungary 2026 constrained, release R2025A v1, 100 m nominal (3 arc-second), EPSG:4326, Float32, NoData −99999, ODbL 1.0 (WorldPop's licence carve-out for constrained products; see `docs/decisions/population_source.md` §8). File: `data/raw/hun_pop_2026_CN_100m_R2025A_v1.tif`.
- Clipped study-area raster: `data/raw/pop_2026_budapest_bbox.tif`, 492 × 312 pixels, 547,749 bytes, SHA-256 `936e282432b62896bb347a440ccf83a7c824b210fb2ac35902205c4168b36f6c`. It is uploaded to the project shared Drive folder together with the other raw inputs.
- Clip command (no resampling, native grid):

  ```bash
  gdal_translate -projwin_srs EPSG:4326 \
    -projwin 18.92 47.61 19.33 47.35 \
    -co COMPRESS=LZW -co PREDICTOR=2 \
    data/raw/hun_pop_2026_CN_100m_R2025A_v1.tif \
    data/raw/pop_2026_budapest_bbox.tif
  ```

- Build: `make population` (runs `scripts/clip_population.py` and `scripts/build_population.py`). Config keys: `demand.population_source`, `demand.population_source_file`, `demand.population_raster_file`, `spatial.h3_resolution`.
- Method: area-weighted overlap in EPSG:23700; a pixel contributes `value × overlap fraction`, assuming people are evenly spread inside the pixel. Only cells wholly inside the study bbox are published, so edge cells are never computed from truncated coverage.
- Result on 2026-11-09: 8,155 cells (7,410 populated, 745 zero), total 1,901,537.4 people. The clipped raster sums 1,918,669.1; the 17,131.7 difference (0.89%) is the dropped edge ring.
- Checks performed: clipped raster sum equals the same window summed from the country raster (difference 0.0); the Parquet sum equals the clipped raster sum minus the edge ring; cell IDs are unique valid H3 indices with no negative populations; the table validates against `PopulationSchema`.
- Pipeline: the `population` stage of `scripts/run_pipeline.py` calls the same `aggregate_population_to_h3` with the same config keys (#76); see §10.4.
