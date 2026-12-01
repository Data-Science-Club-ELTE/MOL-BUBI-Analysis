# Module: Synthetic Route Engine (`src/bubi/routing`)

**Owner**: CS 2  
**Collaborators**: Geoinformatics MSc (Street graph & DEM), Data Science MSc (Trip matrix)

---

## 1. Objective

1. Compute shortest paths between station pairs using Dijkstra on the directed OSM street graph.
2. Weight each directed edge for slope and lane availability:
   $$\text{cost} = \text{length} \times (1 + \alpha \cdot \max(0, \text{grade})) \times
   \begin{cases}
   1, & \text{if a dedicated lane is present} \\
   1 + p, & \text{otherwise}
   \end{cases}$$
   - `alpha` defaults to 3.0; downhill and flat edges receive no uphill penalty.
   - `p` is configurable as `network.no_lane_penalty` and defaults to 0.05 (5%).
     Since the same multiplier applies to every no-lane edge, it does not change the
     shortest-path ordering when all alternatives have no dedicated lane.
   - The uphill penalty applies before the lane preference, so a steep lane can still lose.
   - Bridge and tunnel edges are treated as flat to avoid artificial DEM slopes.
   - Traffic is not modelled (Decision D2).
3. Maintain a **shared route cache** across scenarios (only new station pairs computed).
4. Merge identical routes by summing `trip_count`.
5. Log unroutable pairs and dropped trips.

---

## 2. Data Contracts

### Inputs
- `edges`: `tests/fixtures/sample_edges.parquet`
- `trip_matrix`: `tests/fixtures/sample_trip_matrix.parquet`

### Output: `routes` table
Parquet file saved to `data/processed/routes.parquet` (tested against `tests/fixtures/sample_routes.parquet`).

Build it with the standalone command, not as a `run-pipeline` stage:

```bash
make routes          # or: .venv/bin/python scripts/build_routes.py
```

The baseline matrix has 126,380 station pairs. The router groups them by origin, so one Dijkstra
serves every destination of a source. A 20-origin sample on the 2026-11-27 freeze projects the full
build at roughly 15 minutes. `#77` measures the real cost. `run_pipeline.py` only validates the
table and runs the stages that consume it.

| Field | Type | Description |
|---|---|---|
| `scenario` | `str` | `"baseline"`, `"lane_aware"`, or `"population_only"` |
| `start_station_id` | `str` | Origin station ID |
| `end_station_id` | `str` | Destination station ID |
| `route_type` | `str` | `"synthetic"` (or `"observed"` for real data) |
| `edges` | `str` | JSON array of `edge_id`s traversed, in order, for example `["u-v-0", "v-w-0"]`; observed routes may use a list |
| `trip_count` | `float` | Number of trips on this route |

---

## 3. How to Develop Independently

1. Load sample edges and sample trip matrix:
   ```python
   import geopandas as gpd
   import pandas as pd
   from bubi.contracts.schemas import RoutesSchema

   gdf_edges = gpd.read_parquet("tests/fixtures/sample_edges.parquet")
   df_trips = pd.read_parquet("tests/fixtures/sample_trip_matrix.parquet")
   ```
2. Build a local NetworkX graph from `sample_edges.parquet` and test Dijkstra routing with the slope penalty.
3. Validate output against `RoutesSchema`:
   ```python
   RoutesSchema.validate(df_routes)
   ```
4. Run tests:
   ```bash
   pytest tests/test_contracts.py -k routes
   ```
