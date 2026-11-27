"""Elevation sampling, structure interpolation, and grading, tested on synthetic rasters."""

from pathlib import Path

import geopandas as gpd
import networkx as nx
import numpy as np
import pytest
import rasterio
from shapely.geometry import LineString

from bubi.contracts.schemas import EdgesSchema
from bubi.network.elevation import attach_elevations, load_raster
from bubi.network.graph import extract_per_direction_edges

STEP = 0.001
WEST = 19.0
NORTH = 48.0
SIZE = 10


def _write_raster(
    path: Path,
    values: np.ndarray,
    *,
    west: float = WEST,
    north: float = NORTH,
    dtype: str = "float32",
    area_or_point: str = "Point",
) -> Path:
    height, width = values.shape
    transform = rasterio.transform.from_origin(west - 0.5 * STEP, north + 0.5 * STEP, STEP, STEP)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype=dtype,
        crs="EPSG:4326",
        transform=transform,
    ) as dataset:
        dataset.write(values.astype(dtype), 1)
        dataset.update_tags(AREA_OR_POINT=area_or_point)
    return path


def _empty_values(height: int = SIZE, width: int = SIZE, value: float = 100.0) -> np.ndarray:
    return np.full((height, width), value, dtype="float32")


def _graph(
    coords: dict[int, tuple[float, float]], edges: list[tuple[int, int, dict]]
) -> nx.MultiDiGraph:
    graph = nx.MultiDiGraph()
    for node, (x, y) in coords.items():
        graph.add_node(node, x=x, y=y)
    for u, v, attrs in edges:
        graph.add_edge(u, v, **attrs)
    graph.graph["crs"] = "epsg:4326"
    return graph


def _edges_table(
    coords: dict[int, tuple[float, float]],
    rows: list[tuple[int, int, int, float, bool, bool]],
) -> gpd.GeoDataFrame:
    records = []
    for u, v, key, length_m, is_bridge, is_tunnel in rows:
        records.append(
            {
                "edge_id": f"{u}-{v}-{key}",
                "osm_way_id": 1,
                "length_m": length_m,
                "has_dedicated_lane": False,
                "is_bridge": is_bridge,
                "is_tunnel": is_tunnel,
                "geometry": LineString([coords[u], coords[v]]),
            }
        )
    return gpd.GeoDataFrame(records, crs="EPSG:4326")


def _both(
    u: int,
    v: int,
    length_m: float,
    *,
    bridge: bool = False,
    tunnel: bool = False,
) -> list[tuple[int, int, int, float, bool, bool]]:
    return [
        (u, v, 0, length_m, bridge, tunnel),
        (v, u, 0, length_m, bridge, tunnel),
    ]


def test_bilinear_recovers_a_plane(tmp_path):
    rows = np.arange(SIZE)[:, None]
    cols = np.arange(SIZE)[None, :]
    raster = load_raster(_write_raster(tmp_path / "plane.tif", 100 + 10 * rows + 5 * cols))

    xs = np.array([19.0023, 19.0037])
    ys = np.array([47.9971, 47.9986])
    expected = 100 + 10 * ((NORTH - ys) / STEP) + 5 * ((xs - WEST) / STEP)

    np.testing.assert_allclose(raster.sample(xs, ys), expected, atol=1e-6)


def test_bilinear_uses_interpolated_not_nearest(tmp_path):
    values = _empty_values()
    values[:, 5:] = 200.0
    raster = load_raster(_write_raster(tmp_path / "step.tif", values))

    # Between pixel 4 and pixel 5: bilinear gives the midpoint, nearest does not.
    midpoint_x = WEST + 4.5 * STEP
    np.testing.assert_allclose(raster.sample([midpoint_x], [NORTH])[0], 150.0, atol=1e-6)
    assert raster.nearest([midpoint_x], [NORTH])[0] != 150.0

    # A point at a pixel centre returns that pixel exactly.
    centre_x = WEST + 5 * STEP
    np.testing.assert_allclose(raster.sample([centre_x], [NORTH])[0], 200.0, atol=1e-6)

    outside = raster.sample([WEST - 1.0], [NORTH])
    assert np.isnan(outside[0])


def test_smoothing_averages_a_window(tmp_path):
    values = _empty_values()
    values[5, 5] = 109.0
    raster = load_raster(_write_raster(tmp_path / "spike.tif", values))

    smoothed = raster.smoothed(3)

    # Nine cells average 101 at the spike and at its neighbours; far cells stay 100.
    np.testing.assert_allclose(smoothed.sample([WEST + 5 * STEP], [NORTH - 5 * STEP])[0], 101.0)
    np.testing.assert_allclose(smoothed.sample([WEST + 8 * STEP], [NORTH - 8 * STEP])[0], 100.0)
    assert raster.smoothed(1) is raster
    with pytest.raises(ValueError, match="odd"):
        raster.smoothed(2)


def test_two_tiles_mosaic_keeps_registration(tmp_path):
    left = _empty_values(2, 5, 100.0)
    right = _empty_values(2, 5, 200.0)
    left_path = _write_raster(tmp_path / "left.tif", left)
    right_path = _write_raster(tmp_path / "right.tif", right, west=WEST + 5 * STEP)

    raster = load_raster([left_path, right_path])

    assert raster.values.shape == (2, 10)
    assert raster.transform.a == STEP
    assert raster.transform.c == WEST - 0.5 * STEP
    # First pixel centre of the right tile must read the right tile, not a shift.
    np.testing.assert_allclose(raster.sample([WEST + 5 * STEP], [NORTH])[0], 200.0, atol=1e-6)


def test_bridge_interpolates_between_land_ends(tmp_path):
    coords = {
        1: (WEST + 1 * STEP, NORTH - 3 * STEP),
        2: (WEST + 2 * STEP, NORTH - 3 * STEP),
        3: (WEST + 3 * STEP, NORTH - 3 * STEP),
        8: (WEST + 0 * STEP, NORTH - 3 * STEP),
        5: (WEST + 5 * STEP, NORTH - 3 * STEP),
    }
    values = _empty_values()
    values[3, 1] = 100.0  # node 1, bridge end
    values[3, 2] = 200.0  # node 2, over water
    values[3, 3] = 120.0  # node 3, bridge end
    values[3, 0] = 100.0  # node 8, land
    values[3, 5] = 100.0  # node 5, land
    dem = load_raster(_write_raster(tmp_path / "dem.tif", values))
    water_values = np.zeros((SIZE, SIZE), dtype="uint8")
    water_values[3, 2] = 1
    water = load_raster(_write_raster(tmp_path / "water.tif", water_values, dtype="uint8"))

    graph = _graph(
        coords,
        [
            (8, 1, {"bridge": "no"}),
            (1, 2, {"bridge": "yes"}),
            (2, 3, {"bridge": "yes"}),
            (3, 5, {"bridge": "no"}),
        ],
    )
    rows = [
        (8, 1, 0, 10.0, False, False),
        *[
            (u, v, k, length, bridge, tunnel)
            for u, v, k, length, bridge, tunnel in _both(1, 2, 100.0, bridge=True)
        ],
        *[
            (u, v, k, length, bridge, tunnel)
            for u, v, k, length, bridge, tunnel in _both(2, 3, 100.0, bridge=True)
        ],
        (3, 5, 0, 10.0, False, False),
    ]
    edges = _edges_table(coords, rows)

    result = attach_elevations(graph, edges, dem, water)
    nodes = result.nodes.set_index("node_id")

    assert nodes.loc["2", "source"] == "bridge_interpolated"
    np.testing.assert_allclose(nodes.loc["2", "elevation_m"], 110.0, atol=1e-6)
    assert nodes.loc["1", "source"] == "dem"
    assert nodes.loc["3", "source"] == "dem"

    grades = result.edges.set_index("edge_id")["grade"]
    np.testing.assert_allclose(grades["1-2-0"], 0.10, atol=1e-9)
    np.testing.assert_allclose(grades["2-1-0"], -0.10, atol=1e-9)
    np.testing.assert_allclose(grades["2-3-0"], 0.10, atol=1e-9)
    EdgesSchema.validate(result.edges)


def test_multi_boundary_component_is_harmonic(tmp_path):
    coords = {
        1: (WEST + 3 * STEP, NORTH - 3 * STEP),
        2: (WEST + 4 * STEP, NORTH - 3 * STEP),
        3: (WEST + 3 * STEP, NORTH - 4 * STEP),
        4: (WEST + 3 * STEP, NORTH - 2 * STEP),
        5: (WEST + 5 * STEP, NORTH - 3 * STEP),
        6: (WEST + 3 * STEP, NORTH - 5 * STEP),
        7: (WEST + 3 * STEP, NORTH - 1 * STEP),
    }
    values = _empty_values()
    values[3, 3] = 50.0  # node 1, interior
    values[3, 4] = 100.0  # node 2
    values[4, 3] = 120.0  # node 3
    values[2, 3] = 140.0  # node 4
    dem = load_raster(_write_raster(tmp_path / "dem.tif", values))
    water = load_raster(
        _write_raster(tmp_path / "water.tif", np.zeros((SIZE, SIZE), "uint8"), dtype="uint8")
    )

    rows = []
    for u, v, length in ((1, 2, 100.0), (1, 3, 100.0), (1, 4, 100.0)):
        rows.extend(_both(u, v, length, bridge=True))
    for u, v in ((2, 5), (3, 6), (4, 7)):
        rows.append((u, v, 0, 100.0, False, False))
    graph = _graph(
        coords,
        [
            (1, 2, {"bridge": "yes"}),
            (1, 3, {"bridge": "yes"}),
            (1, 4, {"bridge": "yes"}),
            (2, 5, {}),
            (3, 6, {}),
            (4, 7, {}),
        ],
    )

    result = attach_elevations(graph, _edges_table(coords, rows), dem, water)

    nodes = result.nodes.set_index("node_id")
    np.testing.assert_allclose(nodes.loc["1", "elevation_m"], 120.0, atol=1e-6)
    assert result.report["structures"]["bridge"]["interpolated_components"] == 1


def test_no_land_boundary_is_listed_and_left_alone(tmp_path):
    coords = {1: (WEST + STEP, NORTH), 2: (WEST + 2 * STEP, NORTH)}
    dem = load_raster(_write_raster(tmp_path / "dem.tif", _empty_values()))
    water = load_raster(
        _write_raster(tmp_path / "water.tif", np.zeros((SIZE, SIZE), "uint8"), dtype="uint8")
    )
    graph = _graph(coords, [(1, 2, {"bridge": "yes"})])
    edges = _edges_table(coords, _both(1, 2, 100.0, bridge=True))

    result = attach_elevations(graph, edges, dem, water)

    nodes = result.nodes.set_index("node_id")
    assert (nodes["source"] == "dem").all()
    assert result.report["structures"]["bridge"]["skipped_no_land_boundary"] == 1


def test_deadband_and_mirrors(tmp_path):
    coords = {
        1: (WEST + STEP, NORTH),
        2: (WEST + 2 * STEP, NORTH),
        3: (WEST + 3 * STEP, NORTH),
        4: (WEST + 4 * STEP, NORTH),
    }
    values = _empty_values()
    values[0, 1] = 100.0
    values[0, 2] = 101.0  # 1 m rise, inside the dead band
    values[0, 3] = 100.0
    values[0, 4] = 105.0  # 5 m rise, kept
    dem = load_raster(_write_raster(tmp_path / "dem.tif", values))
    water = load_raster(
        _write_raster(tmp_path / "water.tif", np.zeros((SIZE, SIZE), "uint8"), dtype="uint8")
    )
    graph = _graph(coords, [(1, 2, {}), (2, 1, {}), (3, 4, {}), (4, 3, {})])
    edges = _edges_table(coords, _both(1, 2, 100.0) + _both(3, 4, 100.0))

    result = attach_elevations(graph, edges, dem, water)

    grades = result.edges.set_index("edge_id")["grade"]
    assert grades["1-2-0"] == 0.0
    assert grades["2-1-0"] == 0.0
    np.testing.assert_allclose(grades["3-4-0"], 0.05, atol=1e-9)
    np.testing.assert_allclose(grades["4-3-0"], -0.05, atol=1e-9)
    assert result.report["edges"]["zeroed_by_deadband"] == 2


def test_grade_cap(tmp_path):
    coords = {1: (WEST + STEP, NORTH), 2: (WEST + 2 * STEP, NORTH)}
    values = _empty_values()
    values[0, 1] = 100.0
    values[0, 2] = 200.0
    dem = load_raster(_write_raster(tmp_path / "dem.tif", values))
    water = load_raster(
        _write_raster(tmp_path / "water.tif", np.zeros((SIZE, SIZE), "uint8"), dtype="uint8")
    )
    graph = _graph(coords, [(1, 2, {}), (2, 1, {})])
    edges = _edges_table(coords, _both(1, 2, 100.0))

    result = attach_elevations(graph, edges, dem, water)

    grades = result.edges.set_index("edge_id")["grade"]
    np.testing.assert_allclose(grades["1-2-0"], 0.25, atol=1e-9)
    np.testing.assert_allclose(grades["2-1-0"], -0.25, atol=1e-9)
    assert result.report["edges"]["capped"] == 2


def test_missing_node_outside_raster_gets_no_grade(tmp_path):
    coords = {1: (WEST + STEP, NORTH), 2: (18.0, NORTH)}
    dem = load_raster(_write_raster(tmp_path / "dem.tif", _empty_values()))
    water = load_raster(
        _write_raster(tmp_path / "water.tif", np.zeros((SIZE, SIZE), "uint8"), dtype="uint8")
    )
    graph = _graph(coords, [(1, 2, {})])
    edges = _edges_table(coords, [(1, 2, 0, 100.0, False, False)])

    result = attach_elevations(graph, edges, dem, water)

    nodes = result.nodes.set_index("node_id")
    assert nodes.loc["2", "source"] == "missing"
    assert nodes.loc["2", "reason"] == "outside_dem_tiles"
    assert np.isnan(nodes.loc["2", "elevation_m"])
    assert result.edges["grade"].iloc[0] == 0.0
    assert result.report["edges"]["missing_grade"] == 1


def test_water_node_without_structure_is_missing(tmp_path):
    coords = {1: (WEST + STEP, NORTH), 2: (WEST + 2 * STEP, NORTH)}
    values = _empty_values()
    values[0, 2] = 101.0
    dem = load_raster(_write_raster(tmp_path / "dem.tif", values))
    wet_values = np.zeros((SIZE, SIZE), dtype="uint8")
    wet_values[0, 2] = 1
    water = load_raster(_write_raster(tmp_path / "water.tif", wet_values, dtype="uint8"))
    graph = _graph(coords, [(1, 2, {})])
    edges = _edges_table(coords, [(1, 2, 0, 100.0, False, False)])

    result = attach_elevations(graph, edges, dem, water)

    nodes = result.nodes.set_index("node_id")
    assert nodes.loc["2", "source"] == "missing"
    assert nodes.loc["2", "reason"] == "water_without_structure"
    assert result.report["edges"]["missing_grade"] == 1


def test_edge_extraction_flags_structures():
    coords = {1: (WEST + STEP, NORTH), 2: (WEST + 2 * STEP, NORTH), 3: (WEST + 3 * STEP, NORTH)}
    graph = nx.MultiDiGraph()
    for node, (x, y) in coords.items():
        graph.add_node(node, x=x, y=y)
    graph.graph["crs"] = "epsg:4326"
    graph.add_edge(1, 2, osmid=11, highway="primary", bridge="yes", oneway="no")
    graph.add_edge(2, 3, osmid=12, highway="primary", tunnel="yes", oneway="no")

    edges = extract_per_direction_edges(graph).set_index("edge_id")

    assert bool(edges.loc["1-2-0", "is_bridge"]) is True
    assert bool(edges.loc["1-2-0", "is_tunnel"]) is False
    assert bool(edges.loc["2-3-0", "is_tunnel"]) is True
    assert bool(edges.loc["2-3-0", "is_bridge"]) is False
