"""Tests for routing performance measurements."""

import pytest

from bubi.routing.performance import (
    default_workers,
    estimate_directed_pair_count,
    measure_route_cache,
)
from bubi.routing.router import build_graph


def test_directed_pair_count_estimate():
    assert estimate_directed_pair_count(704) == 494_912
    assert estimate_directed_pair_count(1) == 0
    with pytest.raises(ValueError, match="must not be negative"):
        estimate_directed_pair_count(-1)


def test_default_worker_count_follows_the_cpu(monkeypatch):
    import bubi.routing.performance as performance_module

    monkeypatch.setattr(performance_module.os, "process_cpu_count", lambda: 4, raising=False)
    assert default_workers() == 4
    monkeypatch.setattr(performance_module.os, "process_cpu_count", lambda: None, raising=False)
    assert default_workers() == 1


def test_measurement_times_the_requested_worker_count(
    sample_edges, sample_stations, sample_trip_matrix
):
    trips = sample_trip_matrix.loc[sample_trip_matrix["scenario"] == "baseline"]
    measurement = measure_route_cache(
        build_graph(sample_edges),
        trips,
        sample_stations,
        sample_edges,
        repeats=1,
        workers=2,
    )

    assert measurement.workers == 2
    assert measurement.routed_pairs == 20
    assert measurement.unroutable_pairs == 0


def test_cache_measurement_reports_cold_and_warm_passes(
    sample_edges, sample_stations, sample_trip_matrix
):
    trips = sample_trip_matrix.loc[sample_trip_matrix["scenario"] == "baseline"]
    measurement = measure_route_cache(
        build_graph(sample_edges),
        trips,
        sample_stations,
        sample_edges,
        repeats=1,
    )

    assert measurement.requested_pairs == 20
    assert measurement.routed_pairs == 20
    assert measurement.unroutable_pairs == 0
    assert measurement.cold_pairs_computed == 20
    assert measurement.cold_pairs_cached == 0
    assert measurement.cold_cache_hit_rate == 0
    assert measurement.warm_pairs_computed == 0
    assert measurement.warm_pairs_cached == 20
    assert measurement.warm_cache_hit_rate == 1
    assert measurement.cache_entries == 20
    assert measurement.cache_size_bytes > 0
    assert measurement.missing_grade_edges == 0
