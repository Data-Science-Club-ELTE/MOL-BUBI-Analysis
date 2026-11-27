"""Sample DEM elevations onto the frozen graph and grade every directed edge.

Routing reads a ``grade`` cell from the edges table; it never sees node heights. This module is
therefore the only place that turns raster cells into the signed slope of an edge. Bridge decks sit
over water and tunnel roads sit under hills, so their interior nodes are interpolated from the land
ends before any grade is computed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import geopandas as gpd
import networkx as nx
import numpy as np
import pandas as pd
import rasterio
from affine import Affine
from rasterio.crs import CRS
from rasterio.merge import merge
from rasterio.warp import transform as transform_coordinates

DEFAULT_DEADBAND_M = 2.0
DEFAULT_MAX_GRADE = 0.25


@dataclass(frozen=True)
class Raster:
    """A single-band mosaic with the georeferencing it was read with."""

    values: np.ndarray
    transform: Affine
    crs: CRS
    nodata: float | None = None

    def sample(self, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
        """Bilinearly interpolate the raster at the given coordinates."""
        rows, cols = self._pixel_coordinates(xs, ys)
        return _bilinear(self.values, rows, cols, self.nodata)

    def smoothed(self, window: int = 3) -> "Raster":
        """Return a copy averaged over a square window.

        The DSM carries building and tree tops, so a small mean removes the
        high-frequency part before it becomes a false grade. Edge pixels are
        repeated at the border, and nodata cells do not enter the mean.
        """
        if window < 1 or window % 2 == 0:
            raise ValueError("window must be an odd positive integer")
        if window == 1:
            return self

        values = np.asarray(self.values, dtype="float32")
        if self.nodata is not None:
            values = np.where(values == self.nodata, np.nan, values)
        pad = window // 2
        padded = np.pad(values, pad, mode="edge")
        height, width = values.shape
        total = np.zeros((height, width), dtype="float32")
        count = np.zeros((height, width), dtype="uint16")
        for row in range(window):
            for col in range(window):
                block = padded[row : row + height, col : col + width]
                valid = np.isfinite(block)
                total += np.where(valid, block, 0.0)
                count += valid.astype(np.uint16)
        return Raster(
            values=total / np.maximum(count, 1),
            transform=self.transform,
            crs=self.crs,
            nodata=None,
        )

    def nearest(self, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
        """Read the pixel that contains each point. Used for categorical masks."""
        rows, cols = self._pixel_coordinates(xs, ys)
        row_index = np.floor(rows)
        col_index = np.floor(cols)
        height, width = self.values.shape
        valid = (
            np.isfinite(rows)
            & np.isfinite(cols)
            & (row_index >= 0)
            & (row_index < height)
            & (col_index >= 0)
            & (col_index < width)
        )
        result = np.full(rows.shape, np.nan, dtype=float)
        if valid.any():
            selected = self.values[row_index[valid].astype(int), col_index[valid].astype(int)]
            result[valid] = selected.astype(float)
        return result

    def _pixel_coordinates(self, xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        x = np.asarray(xs, dtype=float)
        y = np.asarray(ys, dtype=float)
        if x.shape != y.shape:
            raise ValueError("x and y coordinates must have the same shape")
        # The transform maps pixel corners, so a pixel centre sits at n + 0.5.
        inverse = ~self.transform
        cols = inverse.a * x + inverse.b * y + inverse.c
        rows = inverse.d * x + inverse.e * y + inverse.f
        return np.asarray(rows, dtype=float), np.asarray(cols, dtype=float)


@dataclass(frozen=True)
class ElevationResult:
    """Node elevations, the graded edges table, and the counts behind them."""

    nodes: pd.DataFrame
    edges: gpd.GeoDataFrame
    report: dict[str, Any]


def load_raster(paths: str | Path | Sequence[str | Path]) -> Raster:
    """Read one or more single-band tiles as one mosaic.

    Tiles must share a CRS. The mosaic keeps the tiles' own transform, so pixel
    registration is whatever the files declare instead of a half-pixel guess.
    """
    if isinstance(paths, (str, Path)):
        paths = [paths]
    resolved = [Path(path) for path in paths]
    if not resolved:
        raise ValueError("at least one raster path is required")

    datasets = []
    try:
        for path in resolved:
            datasets.append(rasterio.open(path))
        crs = datasets[0].crs
        if crs is None:
            raise ValueError(f"{resolved[0]} has no CRS")
        for path, dataset in zip(resolved, datasets):
            if dataset.crs != crs:
                raise ValueError(f"{path} is in {dataset.crs}, expected {crs}")
        values, transform = merge(datasets)
        nodata = datasets[0].nodata
    finally:
        for dataset in datasets:
            dataset.close()

    return Raster(
        values=np.asarray(values[0]),
        transform=transform,
        crs=crs,
        nodata=None if nodata is None else float(nodata),
    )


def attach_elevations(
    graph: nx.MultiDiGraph,
    edges: gpd.GeoDataFrame,
    dem: Raster,
    water_mask: Raster,
    *,
    deadband_m: float = DEFAULT_DEADBAND_M,
    max_grade: float = DEFAULT_MAX_GRADE,
) -> ElevationResult:
    """Sample node heights, interpolate structures, and grade every directed edge.

    Args:
        graph: Frozen bike graph. Nodes must carry ``x`` and ``y``.
        edges: Directed edges table with ``edge_id``, ``length_m``, ``is_bridge``, and
            ``is_tunnel``.
        dem: Elevation mosaic in a metric vertical datum (metres).
        water_mask: Same grid as ``dem``; non-zero pixels are water.
        deadband_m: Height differences at or below this are inside DEM noise.
        max_grade: Absolute cap applied after the dead band.

    Returns:
        The node table, the edges table with ``grade``, and a report dictionary.

    Raises:
        ValueError: if the edges table lacks the structure flags, or the mask grid differs.
    """
    for column in ("is_bridge", "is_tunnel"):
        if column not in edges.columns:
            raise ValueError(f"edges table needs {column!r}; rebuild it with build_street_network")
    if water_mask.crs != dem.crs:
        raise ValueError(f"water mask is in {water_mask.crs}, DEM is in {dem.crs}")

    node_ids, xs, ys = _node_coordinates(graph, dem.crs)
    heights = dem.sample(xs, ys)
    wet = _water_pixels(water_mask, xs, ys, node_ids)

    elevations = pd.Series(heights, index=node_ids, dtype=float)
    sources = pd.Series(
        np.where(np.isfinite(heights), "dem", "missing"),
        index=node_ids,
        dtype=object,
    )
    reasons = pd.Series(
        np.where(np.isfinite(heights), None, "outside_dem_tiles"),
        index=node_ids,
        dtype=object,
    )

    parts = _split_edge_ids(edges)
    report: dict[str, Any] = {"structures": {}}
    for flag, name, source_label in (
        ("is_bridge", "bridge", "bridge_interpolated"),
        ("is_tunnel", "tunnel", "tunnel_interpolated"),
    ):
        _interpolate_structures(
            edges=edges,
            parts=parts,
            elevations=elevations,
            sources=sources,
            wet=wet,
            flag_column=flag,
            name=name,
            source_label=source_label,
            report=report,
        )

    structure_nodes = _structure_nodes(edges, parts)
    for node in node_ids:
        if not wet.get(node, False) or sources.at[node] != "dem":
            continue
        # A sampled height on water is the river surface, not a road. Only a
        # successful structure interpolation above may keep such a node.
        elevations.at[node] = np.nan
        sources.at[node] = "missing"
        reasons.at[node] = (
            "water_structure_not_interpolated"
            if node in structure_nodes
            else "water_without_structure"
        )

    graded, grade_report = _compute_grades(
        edges=edges,
        parts=parts,
        elevations=elevations,
        deadband_m=deadband_m,
        max_grade=max_grade,
    )

    nodes = pd.DataFrame(
        {
            "node_id": node_ids,
            "elevation_m": elevations.to_numpy(dtype=float),
            "source": sources.to_numpy(dtype=object),
            "reason": reasons.to_numpy(dtype=object),
        }
    )

    report["nodes"] = {
        "total": int(len(nodes)),
        "by_source": {str(key): int(value) for key, value in sources.value_counts().items()},
        "missing": int((sources == "missing").sum()),
        "on_water": int(wet.sum()),
    }
    report["edges"] = grade_report
    return ElevationResult(nodes=nodes, edges=graded, report=report)


def _node_coordinates(
    graph: nx.MultiDiGraph, target_crs: CRS
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Node ids and coordinates expressed in the raster CRS."""
    records = [
        (str(node), float(data["x"]), float(data["y"])) for node, data in graph.nodes(data=True)
    ]
    node_ids = np.array([record[0] for record in records], dtype=object)
    xs = np.array([record[1] for record in records], dtype=float)
    ys = np.array([record[2] for record in records], dtype=float)

    graph_crs = graph.graph.get("crs")
    if graph_crs is None:
        if target_crs != CRS.from_epsg(4326):
            raise ValueError(f"graph has no CRS; cannot place it on a raster in {target_crs}")
        return node_ids, xs, ys

    # Transform the nodes, never the raster: reprojecting the raster would
    # resample every height before it is read.
    source_crs = CRS.from_user_input(graph_crs)
    if source_crs != target_crs:
        xs, ys = transform_coordinates(source_crs, target_crs, xs, ys)
    return node_ids, xs, ys


def _water_pixels(mask: Raster, xs: np.ndarray, ys: np.ndarray, node_ids: np.ndarray) -> pd.Series:
    values = mask.nearest(xs, ys)
    wet = values > 0
    if mask.nodata is not None:
        wet &= values != mask.nodata
    return pd.Series(wet, index=node_ids, dtype=bool)


def _split_edge_ids(edges: gpd.GeoDataFrame) -> pd.DataFrame:
    parts = edges["edge_id"].astype(str).str.split("-", n=2, expand=True)
    if parts.shape[1] != 3:
        raise ValueError("every edge_id must look like 'u-v-key'")
    parts.columns = ["u", "v", "key"]
    return parts


def _structure_nodes(edges: gpd.GeoDataFrame, parts: pd.DataFrame) -> set[str]:
    flagged = edges["is_bridge"].to_numpy(dtype=bool) | edges["is_tunnel"].to_numpy(dtype=bool)
    return set(parts.loc[flagged, "u"]) | set(parts.loc[flagged, "v"])


def _interpolate_structures(
    *,
    edges: gpd.GeoDataFrame,
    parts: pd.DataFrame,
    elevations: pd.Series,
    sources: pd.Series,
    wet: pd.Series,
    flag_column: str,
    name: str,
    source_label: str,
    report: dict[str, Any],
) -> None:
    """Replace sampled heights inside flat structures with a harmonic interpolation.

    Ground nodes around the structure are fixed; every other node solves the
    weighted Laplacian, which is exactly linear interpolation on a two-end span
    and stays well posed on forks. Components without a land end are listed and
    left untouched.
    """
    flagged = edges[flag_column].to_numpy(dtype=bool)
    if not flagged.any():
        report["structures"][name] = {"edges": 0, "components": 0}
        return

    structure = edges["is_bridge"].to_numpy(dtype=bool) | edges["is_tunnel"].to_numpy(dtype=bool)
    ground = ~structure
    ground_nodes = set(parts.loc[ground, "u"]) | set(parts.loc[ground, "v"])

    sub_parts = parts.loc[flagged]
    sub_lengths = edges.loc[flagged, "length_m"].to_numpy(dtype=float)
    # Parallel structure edges are rare. Keeping one conductance per node pair
    # avoids counting the mirrored direction twice on one side only.
    weights: dict[tuple[str, str], float] = {}
    for u, v, length in zip(sub_parts["u"], sub_parts["v"], sub_lengths):
        pair = (u, v) if u < v else (v, u)
        weights.setdefault(pair, 1.0 / max(float(length), 1e-9))

    network = nx.Graph()
    network.add_edges_from(zip(sub_parts["u"], sub_parts["v"]))
    components = list(nx.connected_components(network))
    component_of = {node: index for index, comp in enumerate(components) for node in comp}
    grouped: list[list[tuple[tuple[str, str], float]]] = [[] for _ in components]
    for pair, weight in weights.items():
        grouped[component_of[pair[0]]].append((pair, weight))

    interpolated_components = 0
    interpolated_nodes = 0
    already_ground = 0
    skipped_no_boundary = 0
    skipped_singular = 0

    for index, comp in enumerate(components):
        nodes = sorted(comp)
        fixed = [
            node
            for node in nodes
            if node in ground_nodes
            and not bool(wet.get(node, False))
            and np.isfinite(elevations.at[node])
        ]
        if not fixed:
            skipped_no_boundary += 1
            continue
        fixed_set = set(fixed)
        interior = [node for node in nodes if node not in fixed_set]
        if not interior:
            already_ground += 1
            continue

        position = {node: offset for offset, node in enumerate(nodes)}
        laplacian = np.zeros((len(nodes), len(nodes)), dtype=float)
        for (a, b), weight in grouped[index]:
            ia, ib = position[a], position[b]
            laplacian[ia, ia] += weight
            laplacian[ib, ib] += weight
            laplacian[ia, ib] -= weight
            laplacian[ib, ia] -= weight

        interior_index = [position[node] for node in interior]
        fixed_index = [position[node] for node in fixed]
        matrix = laplacian[np.ix_(interior_index, interior_index)]
        fixed_heights = elevations.loc[fixed].to_numpy(dtype=float)
        right_hand = -(laplacian[np.ix_(interior_index, fixed_index)] @ fixed_heights)
        try:
            solution = np.linalg.solve(matrix, right_hand)
        except np.linalg.LinAlgError:
            skipped_singular += 1
            continue

        for node, value in zip(interior, solution):
            elevations.at[node] = float(value)
            sources.at[node] = source_label
        interpolated_components += 1
        interpolated_nodes += len(interior)

    report["structures"][name] = {
        "edges": int(flagged.sum()),
        "components": len(components),
        "interpolated_components": interpolated_components,
        "interpolated_nodes": interpolated_nodes,
        "already_ground": already_ground,
        "skipped_no_land_boundary": skipped_no_boundary,
        "skipped_singular": skipped_singular,
    }


def _compute_grades(
    *,
    edges: gpd.GeoDataFrame,
    parts: pd.DataFrame,
    elevations: pd.Series,
    deadband_m: float,
    max_grade: float,
) -> tuple[gpd.GeoDataFrame, dict[str, int]]:
    """Grade each directed edge and return the table with the counts."""
    length = edges["length_m"].to_numpy(dtype=float)
    start = elevations.reindex(parts["u"].to_numpy()).to_numpy(dtype=float)
    end = elevations.reindex(parts["v"].to_numpy()).to_numpy(dtype=float)
    rise = end - start

    known = np.isfinite(rise)
    grade = np.zeros(len(edges), dtype=float)
    grade[known] = rise[known] / length[known]
    missing_grade = int((~known).sum())

    inside_band = known & (np.abs(rise) <= deadband_m)
    grade[inside_band] = 0.0
    zeroed = int(inside_band.sum())

    above_cap = known & ~inside_band & (np.abs(grade) > max_grade)
    grade = np.clip(grade, -max_grade, max_grade)
    capped = int(above_cap.sum())

    graded = edges.copy()
    graded["grade"] = grade
    return graded, {
        "total": int(len(edges)),
        "zeroed_by_deadband": zeroed,
        "capped": capped,
        "missing_grade": missing_grade,
    }


def _bilinear(
    values: np.ndarray,
    rows: np.ndarray,
    cols: np.ndarray,
    nodata: float | None,
) -> np.ndarray:
    """Blend the four pixels around each continuous pixel coordinate.

    The coordinate system puts a pixel centre at n + 0.5, so the lower-left
    neighbour is ``floor(coord - 0.5)`` and the fraction is what remains.
    Points whose four neighbours leave the raster are NaN, never clamped.
    """
    row_index = np.floor(rows - 0.5)
    col_index = np.floor(cols - 0.5)
    row_fraction = (rows - 0.5) - row_index
    col_fraction = (cols - 0.5) - col_index
    height, width = values.shape

    valid = (
        np.isfinite(rows)
        & np.isfinite(cols)
        & (row_index >= 0)
        & (row_index + 1 < height)
        & (col_index >= 0)
        & (col_index + 1 < width)
    )
    result = np.full(rows.shape, np.nan, dtype=float)
    if not valid.any():
        return result

    r = row_index[valid].astype(int)
    c = col_index[valid].astype(int)
    fr = row_fraction[valid]
    fc = col_fraction[valid]
    z00 = values[r, c].astype(float)
    z01 = values[r, c + 1].astype(float)
    z10 = values[r + 1, c].astype(float)
    z11 = values[r + 1, c + 1].astype(float)

    blended = (
        z00 * (1.0 - fr) * (1.0 - fc)
        + z01 * (1.0 - fr) * fc
        + z10 * fr * (1.0 - fc)
        + z11 * fr * fc
    )
    if nodata is not None:
        invalid = (z00 == nodata) | (z01 == nodata) | (z10 == nodata) | (z11 == nodata)
        blended = np.where(invalid, np.nan, blended)
    result[valid] = blended
    return result
