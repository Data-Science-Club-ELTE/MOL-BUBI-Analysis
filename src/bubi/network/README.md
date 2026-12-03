# Module: Network & Lane Model (`src/bubi/network`)

**Owner**: Geoinformatics MSc  
**Collaborators**: CS 2 (Routing Engine), CS 3 (Corridor Scoring), CS 5 (Station Scoring)

---

## 1. Objective

1. Load Budapest street and walking networks from the clipped Geofabrik extract, with an OSMnx
   download as fallback.
2. Extract **per-direction** dedicated bike-lane status:
   - Handle tags relative to way direction (`cycleway:left/right`, `cycleway=lane|track`, `oneway:bicycle`).
   - Identify parallel cycleways.
   - Define exact OSM tag rules for what counts as a *dedicated bike lane* (per Decision D3).
3. Bind elevation data (DEM) to graph nodes and compute grade/slope per directed edge.
4. Freeze the graph version and persist `edges` table matching `EdgesSchema`.

---

## 2. Data Contracts

### Output: `edges` table
GeoParquet file saved to `data/processed/edges.parquet` (tested against `tests/fixtures/sample_edges.parquet`).

| Field | Type | Description |
|---|---|---|
| `edge_id` | `str` | Unique directed edge identifier formatted as `u-v-key` |
| `osm_way_id` | `int` | Original OpenStreetMap way ID |
| `length_m` | `float` | Edge length in meters (computed in EPSG:23700) |
| `has_dedicated_lane` | `bool` | True if dedicated lane exists in this direction |
| `is_bridge` | `bool` | True when the OSM way is tagged as a bridge |
| `is_tunnel` | `bool` | True when the OSM way is tagged as a tunnel |
| `grade` | `float` | Signed rise over `length_m`; positive is uphill, capped at 0.25 |
| `geometry` | `LineString` | LineString in EPSG:4326 |

### Output: `node_elevations` table
Parquet at `data/processed/node_elevations.parquet`, one row per graph node. It is an operational
artefact for audit, not part of the frozen seven-table contract.

| Field | Type | Description |
|---|---|---|
| `node_id` | `str` | Graph node id; joins the `u` and `v` parts of `edge_id` |
| `elevation_m` | `float` | Height in metres; null only when the node is listed as missing |
| `source` | `str` | `dem`, `bridge_interpolated`, `tunnel_interpolated`, or `missing` |
| `reason` | `str` | Why a missing node has no height (`outside_dem_tiles`, `water_without_structure`) |

### Frozen network artefacts

The build reads a Geofabrik PBF from the project Drive and needs `osmium-tool` on `PATH`. Nothing
under `data/raw/` is committed.

```bash
.venv/bin/python scripts/build_network.py --pbf data/raw/hungary-261121.osm.pbf
```

It clips the PBF to `spatial.study_area_bbox`, keeps ways with a `highway` tag, and writes:

| Artefact | Path | Committed |
|---|---|---|
| Bike graph | `data/raw/budapest_osm_20261121-bike.graphml.gz` | no, in the project Drive |
| Walk graph | `data/raw/budapest_osm_20261121-walk.graphml.gz` | no, in the project Drive |
| Edges table | `data/processed/edges.parquet` | yes |
| Node elevations | `data/processed/node_elevations.parquet` | yes |
| Provenance | `data/processed/network_metadata.json` | yes |

The current freeze is `budapest_osm_20261121`, extract date 2026-11-21. The metadata records the
PBF SHA-256, both graph SHA-256 values, node and edge counts, the dedicated-lane share, and the DEM
inputs and grade counts.

### Elevation and grades

The build reads the two Copernicus GLO-30 tiles and water masks named in
`network.elevation_dem_tiles` and `network.elevation_water_mask_tiles` (checked against their
SHA-256). It averages the surface model over a 3x3 window before sampling, because the DSM carries
building and tree tops that would otherwise become short false climbs; `elevation_smoothing_window`
turns that off with 1. It then samples every graph node bilinearly in the raster CRS, which is
EPSG:4326 like the graph. Water cells are not road heights, so bridge and tunnel interior nodes are
interpolated from their land ends with a weighted Laplacian; on a two-end span this is linear
interpolation by distance. Grades are `(z[v] - z[u]) / length_m`, zeroed when the height difference is
at or below 2.0 m (the DEM's stated relative error), and capped at 0.25. Nodes that cannot be sampled
are listed with a reason in `node_elevations.parquet` and never imputed.

The build needs the DEM directory in place. `--skip-elevation` exists for debugging and leaves the
committed node table untouched, so do not use it for a freeze. The notice for the derived elevations
and grades is in [`docs/decisions/dem_source.md`](../../../docs/decisions/dem_source.md) section 3 and in
[`data/README.md`](../../../data/README.md).

---

## 3. How to Develop Independently

You can develop the tag-parsing and graph-building logic without waiting for any other team member.

1. Test your tag extraction on a small local OSM polygon (e.g., District V).
2. Validate output against `EdgesSchema`:
   ```python
   import geopandas as gpd
   from bubi.contracts.schemas import EdgesSchema

   # Validate sample fixture:
   gdf = gpd.read_parquet("tests/fixtures/sample_edges.parquet")
   EdgesSchema.validate(gdf)
   ```
3. Run tests:
   ```bash
   pytest tests/test_contracts.py -k edges
   ```

---

## 4. Key Open Decisions (Weeks 1–2)
- **DEM source**: Decided: Copernicus DEM GLO-30, 2021 release (`docs/decisions/dem_source.md`).
- **Dedicated lane rule**: Decided, see [`docs/specs/lane_tags.md`](../../../docs/specs/lane_tags.md). It covers
  counted tags, direction defaults, the footway filter, and the `oneway=-1` side swap.
- **Edge granularity**: Decided: OSMnx splits edges where tags change, and `simplify=False` keeps one
  OSM way per edge, so no mixed-tag majority rule is needed.
- **Frozen graph**: The clipped OSM extract and the frozen graph live in the project Drive, not in
  git (`data/raw/` is ignored). Edge IDs stay deterministic because the extract is fixed.
