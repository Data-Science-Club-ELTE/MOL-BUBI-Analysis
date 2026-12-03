"""Snap stations to the nearest node of the street graph (groundwork for route generation).

The edges table has no node table, so node positions are read off the edges: the first point of
an edge's line is its ``u`` node and the last point is its ``v`` node (``edge_id`` is
``u-v-key``). Node ids are strings, exactly as they appear in ``edge_id``.

Distances are measured in EPSG:23700 (metres), never in degrees.
"""

from __future__ import annotations

import logging

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

ANALYSIS_CRS = "EPSG:23700"
EXCHANGE_CRS = "EPSG:4326"

# A station further than this from every node is flagged instead of snapped. Not agreed yet:
# an assumption of roughly a block or two, to be tuned on the real graph.
DEFAULT_MAX_SNAP_DISTANCE_M = 200.0

logger = logging.getLogger(__name__)


def snap_stations(
    stations: pd.DataFrame,
    edges: gpd.GeoDataFrame,
    max_distance_m: float = DEFAULT_MAX_SNAP_DISTANCE_M,
) -> pd.DataFrame:
    """Snap every station to its nearest graph node.

    ``stations`` needs ``station_id``, ``lat`` and ``lon`` (see ``StationsSchema``); ``edges``
    follows ``EdgesSchema``. Returns one row per station with ``station_id``, ``node_id``,
    ``distance_m`` (to the nearest node, in metres) and ``too_far``.

    A station more than ``max_distance_m`` from every node is flagged (``too_far=True``) and gets
    no ``node_id``, so it is never snapped silently.
    """
    node_ids, node_x, node_y = _nodes(edges)
    station_x, station_y = _project(stations["lon"], stations["lat"], EXCHANGE_CRS)

    nearest = np.empty(len(stations), dtype=int)
    distance_m = np.empty(len(stations))
    for i, (x, y) in enumerate(zip(station_x, station_y)):
        to_nodes = np.hypot(node_x - x, node_y - y)
        nearest[i] = to_nodes.argmin()
        distance_m[i] = to_nodes[nearest[i]]

    # written so that a NaN distance (missing coordinates) also counts as too far
    too_far = ~(distance_m <= max_distance_m)

    snapped = pd.DataFrame(
        {
            "station_id": stations["station_id"].tolist(),
            "node_id": [None if far else node_ids[i] for i, far in zip(nearest, too_far)],
            "distance_m": distance_m,
            "too_far": too_far,
        }
    )
    if too_far.any():
        logger.warning(
            "%d station(s) are further than %.0f m from the graph and were not snapped: %s",
            too_far.sum(),
            max_distance_m,
            ", ".join(snapped.loc[snapped["too_far"], "station_id"]),
        )
    return snapped


def _split_edge_ids(edges: gpd.GeoDataFrame) -> tuple[np.ndarray, np.ndarray]:
    """The ``u`` and ``v`` node ids of every ``edge_id`` of the form ``u-v-key``."""
    parts = edges["edge_id"].astype(str).str.split("-", n=2, expand=True)
    if parts.shape[1] != 3 or parts.isna().any().any():
        bad = parts.isna().any(axis=1)
        first_bad = str(edges["edge_id"].to_numpy()[bad.to_numpy().argmax()])
        raise ValueError(f"edge_id must look like 'u-v-key', got {first_bad!r}")
    return parts[0].to_numpy(), parts[1].to_numpy()


def _nodes(edges: gpd.GeoDataFrame) -> tuple[list[str], np.ndarray, np.ndarray]:
    """Node ids and their EPSG:23700 coordinates, read off the ends of the edge lines.

    One vectorised pass over the 744k frozen edges: pulling every coordinate to Python
    would cost several seconds of the route build for 370k unique nodes.
    """
    if len(edges) == 0:
        raise ValueError("edges table is empty: there are no nodes to snap to")

    u_ids, v_ids = _split_edge_ids(edges)
    geometries = edges.geometry.to_numpy()
    coords = shapely.get_coordinates(geometries)
    counts = shapely.get_num_coordinates(geometries)
    ends = np.cumsum(counts)

    # Alternate u, v per edge so the first-seen node order matches the edge order.
    node_ids = np.empty(2 * len(edges), dtype=object)
    node_ids[0::2] = u_ids
    node_ids[1::2] = v_ids
    node_xy = np.empty((2 * len(edges), 2))
    node_xy[0::2] = coords[ends - counts]
    node_xy[1::2] = coords[ends - 1]

    frame = pd.DataFrame({"node_id": node_ids, "x": node_xy[:, 0], "y": node_xy[:, 1]})
    frame = frame.drop_duplicates(subset="node_id", keep="first").reset_index(drop=True)

    crs = edges.crs if edges.crs is not None else EXCHANGE_CRS
    x, y = _project(frame["x"].to_numpy(), frame["y"].to_numpy(), crs)
    return frame["node_id"].tolist(), x, y


def _project(x, y, crs) -> tuple[np.ndarray, np.ndarray]:
    """Project coordinates given in ``crs`` to EPSG:23700; returns x and y arrays in metres."""
    points = gpd.GeoSeries(gpd.points_from_xy(x, y), crs=crs).to_crs(ANALYSIS_CRS)
    return points.x.to_numpy(), points.y.to_numpy()
