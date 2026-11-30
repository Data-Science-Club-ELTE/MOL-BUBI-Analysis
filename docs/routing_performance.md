# Routing Performance and Cache Baseline

## Rerun the measurement

From the repository root, run:

```bash
make measure-routing
```

On Windows, use the project's Windows virtual-environment path:

```powershell
make measure-routing PYTHON=.venv/Scripts/python.exe
```

The command loads the sample edges, stations, and trips, builds the graph, and measures three
cold and warm passes over the baseline scenario. The sample expansion scenarios refer to
proposed stations that are not in the sample station table, so they are excluded from this
fixture benchmark. Add `--repeats 5` to `ROUTING_ARGS` to use five timed passes.

The script also accepts `--edges`, `--stations`, and `--trips` to select different inputs.
Those options replace the fixture measurement; the printed city-scale figure remains a linear
extrapolation from the selected input's time per routed pair.

## What the report measures

- **Time per routed pair** is the median `route_station_pairs` call time divided by the number
  of successfully routed pairs. It includes spatial snapping and unroutable-pair reporting;
  graph construction is reported separately and excluded from this timing.
- **Cache hit rate** is the router's cached-pair count divided by computed plus cached pairs.
  Cold passes use empty caches. Warm passes reuse the cache filled by a cold pass.
- **Routes avoided** is the number of pairs served from cache on the warm replay.
- **Cache memory** estimates the Python size of the dictionary, keys, and paths. It is not
  process RSS.
- **Missing-grade edges** are reported separately using the router's `missing_grade_edges`
  count from #67. The sample fixture has no `grade` column, so its count is zero. On edges with
  a `grade` column, NaN grades are counted and routed as flat.

The cache only saves work when a pair is requested again. For a one-pass workload with no
repeated pairs, it avoids no searches and retains memory unnecessarily. Compare cold and warm
times for the measured workload: if the warm replay is not faster, caching did not pay off at
that scale. The route cache has no eviction limit; its memory remains held while the dictionary
is retained.

## Budapest-scale estimate

When present, the script reads the city station count from
`data/processed/stations.parquet` and the distinct baseline pair count from
`data/processed/trip_matrix.parquet`. In this checkout those are 704 stations and 126,380
directed pairs. If the processed trip matrix is absent, it uses the all-to-all upper bound
`stations * (stations - 1)` (494,912 pairs for 704 stations).

The default script run multiplies fixture time per routed pair by the selected city pair
count. This is a **linear estimate, not a forecast**. The fixture graph has only five nodes and
eight directed edges; city graph size, shortest-path lengths, and snapping costs differ
substantially.

## Observed fixture baseline

Example run on 2026-11-30 on Windows:

| Metric | Result |
|---|---:|
| Fixture graph | 5 nodes, 8 directed edges |
| Baseline routed / unroutable pairs | 20 / 0 |
| Cold median | 0.015602 s (0.780 ms per routed pair) |
| Cold cache hits | 0 / 20 (0.0%) |
| Warm median | 0.010561 s (0.528 ms per routed pair) |
| Warm cache hits | 20 / 20 (100.0%) |
| Routes avoided on warm replay | 20 |
| Cache retained | 20 routes, approximately 5,615 bytes |
| Missing-grade edges | 0; fixture has no `grade` column |
| City pair workload | 126,380 distinct pairs across 704 stations |
| Linear cold / warm estimate | 98.6 s / 66.7 s |

On this fixture, one warm replay avoided 20 shortest-path computations and saved about 0.005 s.
The estimated city times only scale the fixture per-pair measurement; they do not capture the
cost of routing across the city graph.
