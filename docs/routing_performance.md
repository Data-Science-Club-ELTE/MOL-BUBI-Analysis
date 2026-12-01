# Routing Performance and Cache Baseline

## Rerun the measurement

From the repository root, run the fixture benchmark:

```bash
make measure-routing
```

On Windows, use the project's Windows virtual-environment path:

```powershell
make measure-routing PYTHON=.venv/Scripts/python.exe
```

To measure the real Budapest matrix instead of the fixture, point the script at the processed
tables. One cold pass takes a few minutes with workers, longer in one process:

```bash
make measure-routing ROUTING_ARGS="--edges data/processed/edges.parquet \
  --stations data/processed/stations.parquet \
  --trips data/processed/trip_matrix.parquet --repeats 1"
```

`--workers N` sets the worker process count. The default, `0`, takes the CPU count this process
may use (`os.process_cpu_count()`), the same default as `make routes`; `--workers 1` measures a
single process. The sample expansion scenarios refer to proposed stations that are not in the
sample station table, so only the baseline scenario is timed.

## What the report measures

- **Time per routed pair** is the median `route_station_pairs` call time divided by the number
  of successfully routed pairs. It includes spatial snapping and unroutable-pair reporting;
  graph construction is reported separately and excluded from this timing.
- **Time per source** is the same call time divided by the number of distinct origin stations.
  This is the router's real cost unit: one Dijkstra from a source reaches every destination of
  that source, so adding destinations to a source is nearly free. The city matrix averages 349
  routed pairs per source, the fixture 4.
- **Cache hit rate** is the router's cached-pair count divided by computed plus cached pairs.
  Cold passes use empty caches. Warm passes reuse the cache filled by a cold pass.
- **Routes avoided** is the number of pairs served from cache on the warm replay.
- **Cache memory** estimates the Python size of the dictionary, keys, and paths. It is not
  process RSS.
- **Missing-grade edges** use the router's `missing_grade_edges` count from #67. The sample
  fixture has no `grade` column, so its count is zero.

The cache only saves work when a pair is requested again. For a one-pass workload with no
repeated pairs it avoids no searches and retains memory unnecessarily. The route cache has no
eviction limit; at city scale it holds every routed path in memory for as long as the dictionary
lives.

## Why the pair count is not a scale factor

The script prints a Budapest-scale figure by multiplying the measured time per routed pair by
the city pair count. That figure is **not** a forecast, and this project has measured it being
wrong in both directions. From the fixture it gives 96 s for the city matrix, while the same
matrix takes 936 s in one process and 209 s with six workers, because a city source costs a full
Dijkstra over 744k edges no matter how many destinations it has. Treat the printed figure as a
fixture sanity check only, and quote the city row of the table below for anything a reader would
rely on.

## Observed baseline

Measured on 2026-12-01 on a Linux laptop with an AMD Ryzen 5 4500U (6 cores, no SMT), Python
3.14. The city rows ran while the machine was busy (load average 3 to 5), so treat those times
as conservative; the same build on the same laptop took 174 s with the power profile set to
performance.

| Metric | Fixture, 5 nodes / 20 pairs | City matrix, 369,737 nodes / 126,380 pairs |
|---|---:|---:|
| One process, cold | 0.0153 s; 0.763 ms per pair; 5 sources | 935.6 s; 7.53 ms per pair; 2.63 s per source |
| Six workers, cold | 0.0400 s; 1.999 ms per pair; 5 sources | 209.1 s; 1.683 ms per pair; 0.587 s per source |
| Six workers, warm replay | 0.0108 s; 100% cached | 20.7 s; 100% cached |
| One process, warm replay | 0.0145 s; 100% cached | 244.5 s; 100% cached |
| Baseline routed / unroutable pairs | 20 / 0 | 124,256 / 2,124 |
| Cache retained | 20 routes, about 6.9 kB | 124,256 routes, about 2.07 GB |
| Graph build (excluded above) | 0.0005 s | 5.4 s |
| Missing-grade edges | 0; fixture has no `grade` column | 0 |

The six-worker run is slower on the fixture and 4.5x faster on the city matrix. Starting a pool
costs more than routing five nodes, so the fixture should always be measured with
`--workers 1` when the number itself matters.

The city numbers were taken before and after the routing changes in #119: 935.6 s cold and
244.5 s warm in one process before it, 209.1 s cold and 20.7 s warm with six workers after it.
Most of the warm-pass improvement is not parallelism; it is the unroutable report reusing the
routed pairs instead of walking the graph once more per source.

## Cache economics

At city scale the cache holds 124,256 paths and about 2.07 GB of Python objects, roughly 16.6 kB
per route. That is affordable for a single scenario build and not something to keep alive across
scenarios on a smaller machine. Even with an unlimited cache the warm replay
still costs 20.7 s, because every row is rebuilt from the cached paths and regrouped for output.

The measured warm saving on the city matrix is 188 s at six workers, so the cache pays for
itself when scenarios rehearse the same pairs. If a workload has no repeated pairs, pass a
throwaway cache and let it go out of scope.
