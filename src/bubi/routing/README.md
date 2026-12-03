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
3. Route sources in parallel worker processes, so one build uses every CPU core.
4. Maintain a **shared route cache** across scenarios (only new station pairs computed).
5. Merge identical routes by summing `trip_count`.
6. Log unroutable pairs and dropped trips.

---

## 2. Data Contracts

### Inputs
- `edges`: `tests/fixtures/sample_edges.parquet`
- `trip_matrix`: `tests/fixtures/sample_trip_matrix.parquet`

### Output: `routes` table
Parquet file saved to `data/processed/routes.parquet` (tested against `tests/fixtures/sample_routes.parquet`).

Build it with the standalone command, not as a `run-pipeline` stage:

```bash
make routes                              # one worker process per CPU core
make routes ROUTES_ARGS="--workers 2"    # cap the parallelism
```

The baseline matrix has 126,380 station pairs. The router groups them by origin, so one Dijkstra
serves every destination of a source, and it hands whole sources to the worker processes. Splitting
by pair instead would repeat a Dijkstra per destination. Routing is pure Python in NetworkX, so
worker processes, not threads, are what spread it over cores; on Linux the workers inherit the graph
copy-on-write, so no worker pays to load it.

The default worker count is read from the machine, never hard-coded: ``os.process_cpu_count()`` gives
the cores this process may actually use, CPU affinity and cgroup quotas included, so a four-core
laptop runs four workers and an eight-core one runs eight.

The unroutable report reuses what routing proved. It takes the routed node pairs and marks only the
remainder as `no_path`, instead of walking the graph once more per source; that second walk alone
cost 228 s on the full matrix. A full build of the 2026-11-27 freeze takes about 240 s on six cores,
or 178 s with the laptop on its performance power profile; the previous single-process build took
about 880 s on the same machine. Output rows do not depend on the worker count: the six-worker build
wrote a table identical to the single-process one.

Station snapping reads node positions in one vectorised pass over the edges (5 s instead of 10 s on
the frozen table), which matters because it runs before the workers start. Graph construction is
still a Python loop over 744k edges, about 5 s, and it is the last fixed cost around routing.

Progress prints to stderr as a percentage of sources finished:

```
routing 126,380 pairs with alpha=3, no_lane_penalty=0.05 on 744,298 directed edges using 6 worker process(es)
  routing  41.0% (146/356 sources, 101 s)
```

`run_pipeline.py` only validates the table and runs the stages that consume it.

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
