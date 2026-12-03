"""Interactive Streamlit + Folium dashboard for MOL Bubi recommendations.

The layout follows ``WIREFRAME.md``. It reads the contract tables through
:mod:`bubi.dashboard.data` (pipeline outputs or sample fixtures, never an external
API) and shows a clear message instead of crashing when data is missing or invalid.
Week 2 draws the whole Budapest street network as one GeoJSON layer coloured by
per-direction lane status, with direction arrows drawn in the browser and a legend.

Run with ``make dashboard``.
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path

import folium
import geopandas as gpd
import h3
import numpy as np
import pandas as pd
import shapely
import streamlit as st
from branca.element import Element, MacroElement, Template
from streamlit_folium import st_folium

from bubi.contracts.schemas import CorridorsSchema, StationCandidatesSchema
from bubi.corridors.scoring import calculate_edge_route_volumes
from bubi.dashboard.comparison import ScenarioSummary, build_scenario_summary
from bubi.dashboard.data import (
    BUDAPEST_CENTER,
    DATA_DIR_ENV,
    EXPORTS_DIR,
    SCENARIOS,
    DashboardData,
    DashboardDataError,
    as_id_list,
    cell_center,
    demo_notice_text,
    fixture_notes,
    for_scenario,
    load_config,
    load_dashboard_data,
    missing_table_message,
    proposed_stations,
    resolve_exports_dir,
    resolve_table_paths,
)
from bubi.scenarios.runner import LABEL_ROBUST, LABEL_STATION_DEPENDENT

LANE_COLOR = "#2b8a3e"  # lane exists in this direction
NO_LANE_COLOR = "#adb5bd"  # no lane in this direction
GAP_COLOR = "#e8590c"  # priority corridor (gap)
STATION_COLOR = "#1c7ed6"
PROPOSED_COLOR = "#2b8a3e"
POPULATION_COLOR = "#f08c00"
# The densest cell is opaque enough to stand out and still lets the street network show through.
POPULATION_MAX_OPACITY = 0.9
ROBUST_COLOR = "#1864ab"  # top-k in all three scenarios
STATION_DEPENDENT_COLOR = "#e8590c"  # top-k only when expansion stations exist
DIFF_CORRIDOR_COLOR = "#d6336c"  # corridor absent from the baseline top-k


def _hex_gradient(light: str, dark: str, n: int) -> tuple[str, ...]:
    """``n`` colours from ``light`` to ``dark``, evenly spaced and lightest first."""
    ends = [[int(color[i : i + 2], 16) for i in (1, 3, 5)] for color in (light, dark)]
    return tuple(
        "#%02x%02x%02x" % tuple(int(round(a + (b - a) * t)) for a, b in zip(*ends))
        for t in np.linspace(0, 1, n)
    )


# Route volume is a magnitude, so one hue from light to dark. Violet stays clear of the
# station blue, lane green/grey and corridor orange; the lightest shade keeps >= 2.6:1
# contrast on both basemaps, so it is still visible.
ROUTE_LIGHT_COLOR = "#9775fa"  # fewest trips
ROUTE_DARK_COLOR = "#4527a0"  # most trips
# Enough shades that neighbouring volumes look different without a per-edge colour string.
ROUTE_LEVELS = 32
ROUTE_COLORS = _hex_gradient(ROUTE_LIGHT_COLOR, ROUTE_DARK_COLOR, ROUTE_LEVELS)
ROUTE_WEIGHTS = tuple(np.linspace(2.5, 7.5, ROUTE_LEVELS).tolist())
# Further out than the lane lines (LANE_OFFSET_M) so a route never hides the lane colour.
ROUTE_OFFSET_M = 10.0
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
ROUTE_FIELDS = ("id", "volume", "heading", "lane", "step", "coords")
EMPTY_ROUTE_DATA = json.dumps(dict.fromkeys(ROUTE_FIELDS, []))

LANE_WEIGHT = 4
NO_LANE_WEIGHT = 2.5
# Both directions of a street share one geometry; each is drawn this far to the
# right of its direction of travel so the two sit side by side.
LANE_OFFSET_M = 4.0
# One arrowhead per lane edge, at the edge midpoint. Its width is the lane's own stroke
# width, so it sits inside the lane line; it is white because it is painted inside the
# green lane. All sizes are screen pixels, so the glyph set is rebuilt only on zoom.
LANE_ARROW_COLOR = "#ffffff"
LANE_ARROW_SIZE_PX = 8
# Corridors carry the same arrowhead, as wide as their own stroke.
CORRIDOR_WEIGHT = 7
CORRIDOR_ARROW_SIZE_PX = 12
# Existing-station markers shrink when zoomed out: 704 dots of the street-zoom size would
# cover the city network. The radius ramps between these zooms, clamped at both ends.
STATION_RADIUS = 6
STATION_MIN_RADIUS = 2
STATION_FULL_ZOOM = 15
STATION_SMALL_ZOOM = 11
METRIC_CRS = "EPSG:32634"  # UTM zone 34N, metres, covers Budapest
SIMPLIFY_M = 1.0
# About 1 m. Rounding coordinates keeps the city-wide layer small enough to load quickly.
COORD_PRECISION = 1e-5

# Colours are picked in the browser, so the page carries no per-edge style data.
LANE_STYLE_JS = (
    "function (feature) {\n"
    '  var lane = feature.properties.lane === "yes";\n'
    "  return {\n"
    f'    color: lane ? "{LANE_COLOR}" : "{NO_LANE_COLOR}",\n'
    f"    weight: lane ? {LANE_WEIGHT} : {NO_LANE_WEIGHT},\n"
    "    opacity: 0.85\n"
    "  };\n"
    "}"
)

# CartoDB basemaps now need an API key; both of these work without one.
BASEMAPS = {
    "OpenStreetMap": {"tiles": "OpenStreetMap"},
    "Light grey (Esri)": {
        "tiles": (
            "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/"
            "World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}"
        ),
        "attr": "Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; OpenStreetMap contributors",
        # tiles stop at zoom 16; Leaflet scales them up beyond that
        "max_native_zoom": 16,
        "max_zoom": 19,
    },
}

# Required by the source licences; see docs/reference/source_inventory.md.
DATA_ATTRIBUTION = (
    "Data source: BKK Zrt., "
    "[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). "
    "Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) (ODbL). "
    "Population: WorldPop R2025A v1, constrained, 2026 (ODbL)."
)

SCENARIO_HELP = {
    "baseline": "Existing Futár stations only.",
    "lane_aware": "Existing + proposed stations scored by population × lane connectivity.",
    "population_only": "Existing + proposed stations scored by population only.",
}


@dataclass
class Settings:
    scenario: str
    basemap: str
    show_stations: bool
    show_proposed: bool
    show_population: bool
    show_lanes: bool
    show_routes: bool
    show_corridors: bool
    top_n: int
    show_diff: bool = False
    walk_coverage_m: float = 350.0


# ---------------------------------------------------------------- data access


@st.cache_resource(show_spinner="Loading data tables…")
def _cached_load(data_dir_override: str | None, files_changed_at: float) -> DashboardData:
    """Shared, read-only tables; ``files_changed_at`` reloads them after data changes."""
    return load_dashboard_data()


@st.cache_resource(show_spinner="Preparing the street layer…")
def _cached_lane_geojson(data_dir_override: str | None, files_changed_at: float) -> str:
    return lane_status_geojson(_cached_load(data_dir_override, files_changed_at).get("edges"))


@st.cache_resource(show_spinner="Preparing the route-volume layer…")
def _cached_route_layer(
    data_dir_override: str | None, files_changed_at: float, scenario: str
) -> RouteLayer:
    """Built once per scenario, so toggling layers or switching back is instant."""
    data = _cached_load(data_dir_override, files_changed_at)
    return route_volume_layer(data.get("edges"), for_scenario(data.get("routes"), scenario))


def _latest_change() -> float:
    paths = [path for path, _ in resolve_table_paths().values() if path.exists()]
    return max((path.stat().st_mtime for path in paths), default=0.0)


@st.cache_resource(show_spinner="Comparing scenarios…")
def _cached_summary(
    data_dir_override: str | None, files_changed_at: float, walk_coverage_m: float
) -> ScenarioSummary:
    """One comparison state for all scenarios, rebuilt only after a table changes."""
    return build_scenario_summary(
        _cached_load(data_dir_override, files_changed_at), walk_coverage_m=walk_coverage_m
    )


def route_volume_per_edge(routes: pd.DataFrame) -> pd.Series:
    """Total trips crossing each directed edge in the given routes (one scenario).

    Uses the corridor module's counting rules, so the map shows the same volumes that
    corridor scoring ranks: a route that passes an edge twice counts once.

    Raises:
        ValueError: if the routes table is malformed (see ``calculate_edge_route_volumes``).
    """
    if routes.empty:
        return pd.Series(dtype=float)
    volumes = calculate_edge_route_volumes(routes)
    return volumes.groupby("edge_id")["volume"].sum()


# ---------------------------------------------------------------- map helpers


def offset_line(
    coords: list[tuple[float, float]], meters: float = 4.0
) -> list[tuple[float, float]]:
    """Shift a (lon, lat) line a few metres to its right and return (lat, lon) points.

    Both directions of a street share one geometry, so without the shift the
    reverse direction would be drawn exactly on top of the forward one.
    """
    if len(coords) < 2:
        return [(lat, lon) for lon, lat in coords]
    (lon0, lat0), (lon1, lat1) = coords[0], coords[-1]
    lat_m = 111_320.0
    lon_m = 111_320.0 * math.cos(math.radians((lat0 + lat1) / 2))
    dx, dy = (lon1 - lon0) * lon_m, (lat1 - lat0) * lat_m
    length = math.hypot(dx, dy) or 1.0
    # right-hand normal of the direction of travel
    off_lon, off_lat = (dy / length) * meters / lon_m, (-dx / length) * meters / lat_m
    return [(lat + off_lat, lon + off_lon) for lon, lat in coords]


def shift_right(lines: np.ndarray, distance: float) -> np.ndarray:
    """Move every vertex of each line ``distance`` to the right of travel.

    ``lines`` are LineStrings in a metric CRS. Each vertex moves along the average
    right-hand normal of the segments next to it. On sharp bends the shift is a little
    shorter than ``distance``, which is invisible at a few metres. This is about ten
    times faster than ``shapely.offset_curve`` on a city-wide network.
    """
    coords, line_index = shapely.get_coordinates(lines, return_index=True)
    segments = np.diff(coords, axis=0)
    lengths = np.hypot(segments[:, 0], segments[:, 1])
    # Skip the step from one line's last point to the next line's first, and repeated points.
    real = (line_index[1:] == line_index[:-1]) & (lengths > 0)
    unit = np.zeros_like(segments)
    unit[real] = segments[real] / lengths[real, None]
    right = np.column_stack([unit[:, 1], -unit[:, 0]])  # (dx, dy) turned 90° clockwise

    normals = np.zeros_like(coords)
    normals[:-1] += right  # each segment pushes its start point
    normals[1:] += right  # and its end point
    norms = np.hypot(normals[:, 0], normals[:, 1])
    normals[norms > 0] /= norms[norms > 0, None]
    # A point touching only zero-length segments takes the direction of its nearest
    # neighbour on the same line; a line that is a single repeated point stays put.
    normals[norms == 0] = np.nan
    by_line = pd.DataFrame(normals).groupby(line_index)
    normals = by_line.ffill().groupby(line_index).bfill().fillna(0.0).to_numpy()
    return shapely.linestrings(coords + distance * normals, indices=line_index)


def lane_status_geojson(edges: gpd.GeoDataFrame | None) -> str:
    """Every directed edge with a dedicated lane as GeoJSON text.

    The result is a FeatureCollection with one ``{"lane": "yes"}`` feature holding a
    MultiLineString of all lane directions. Directions without a lane are omitted. One
    feature instead of one per edge keeps the page small and lets the browser draw the
    whole city at once.

    Each edge (a LineString) is moved ``LANE_OFFSET_M`` to the right of travel so both
    directions of a street stay visible, simplified to ``SIMPLIFY_M`` and rounded to
    about 1 m.
    """
    if edges is None or edges.empty:
        return '{"type":"FeatureCollection","features":[]}'
    has_lane = edges["has_dedicated_lane"].to_numpy(dtype=bool)
    if not has_lane.any():
        return '{"type":"FeatureCollection","features":[]}'
    source = gpd.GeoSeries(edges.geometry.values[has_lane], crs=edges.crs or "EPSG:4326")
    simplified = source.to_crs(METRIC_CRS).simplify(SIMPLIFY_M)
    shifted = shift_right(simplified.to_numpy(), LANE_OFFSET_M)
    lines = (
        gpd.GeoSeries(shifted, crs=METRIC_CRS)
        .to_crs("EPSG:4326")
        .set_precision(COORD_PRECISION, mode="pointwise")
        .to_numpy()
    )
    geometry = shapely.to_geojson(shapely.multilinestrings(lines))
    return (
        '{"type":"FeatureCollection","features":['
        f'{{"type":"Feature","properties":{{"lane":"yes"}},"geometry":{geometry}}}'
        "]}"
    )


@dataclass
class RouteLayer:
    """Everything the map needs to draw route volumes for one scenario."""

    data: str  # compact JSON, see route_volume_layer()
    legend: list[tuple[str, str]]  # (swatch HTML, label)
    label: str  # what kind of routes these are, shown on the layer (D5)
    notes: list[str]
    n_edges: int = 0


def volume_levels(volumes: np.ndarray) -> np.ndarray:
    """Where each volume sits on the light-to-dark scale, from 0 to ``ROUTE_LEVELS - 1``.

    Volumes are ranked rather than scaled linearly, so a handful of very busy edges does not
    flatten the rest of the city into one pale shade. Equal volumes share a level. When every
    volume is the same there is nothing to rank, so they all take the darkest level and stand
    out on the map.
    """
    volume = np.asarray(volumes, dtype=float)
    if volume.size == 0:
        return np.array([], dtype=int)
    if volume.size == 1 or volume.max() == volume.min():
        return np.full(volume.size, ROUTE_LEVELS - 1)
    rank = pd.Series(volume).rank(method="average").to_numpy()
    return np.round((rank - 1) / (volume.size - 1) * (ROUTE_LEVELS - 1)).astype(int)


def _volume_text(volume: float) -> str:
    """Whole trips from 10 up; one decimal below, so a small volume never reads as 0."""
    if volume >= 10:
        return f"{volume:,.0f}"
    return f"{volume:.1f}".removesuffix(".0")


def compass_headings(lines: np.ndarray) -> np.ndarray:
    """Eight-point compass heading from the first to the last point of each metric line."""
    start, end = shapely.get_point(lines, 0), shapely.get_point(lines, -1)
    dx = shapely.get_x(end) - shapely.get_x(start)
    dy = shapely.get_y(end) - shapely.get_y(start)
    bearing = np.degrees(np.arctan2(dx, dy)) % 360
    return np.array(COMPASS)[np.round(bearing / 45).astype(int) % len(COMPASS)]


def route_layer_label(routes: pd.DataFrame) -> str:
    if routes is None or routes.empty or "route_type" not in routes:
        return "Synthetic demo data (D5): not observed cycling"
    kinds = set(routes["route_type"])
    if kinds == {"synthetic"}:
        return "Synthetic demo data (D5): not observed cycling"
    if kinds == {"observed"}:
        return "Observed routes"
    return "Synthetic + observed routes"


def _flat_coords(lines: np.ndarray) -> list[list[float]]:
    """Each line's coordinates as one flat ``[lon, lat, lon, lat, …]`` list.

    Rounding to 5 decimals (about 1 m) also keeps the numbers short in JSON.
    """
    coords, line_index = shapely.get_coordinates(lines, return_index=True)
    starts = np.flatnonzero(np.diff(line_index)) + 1
    return [part.ravel().tolist() for part in np.split(np.round(coords, 5), starts)]


def route_volume_layer(edges: gpd.GeoDataFrame, routes: pd.DataFrame) -> RouteLayer:
    """Route volume per directed edge for one scenario's routes, ready to draw.

    One line per edge that any route uses, shifted ``ROUTE_OFFSET_M`` to the right of
    travel (the same convention as the lane layer), coloured on a purple gradient from the
    fewest to the most trips, and widened with the volume.
    ``RouteLayer.data`` is compact JSON with one array per field, index-aligned:
    ``id``, ``volume``, ``heading`` (compass point), ``lane`` (1 = lane in this
    direction), ``step`` (index into ``ROUTE_COLORS``/``ROUTE_WEIGHTS``) and ``coords``
    (flat ``[lon, lat, lon, lat, …]`` per edge). City-wide, GeoJSON with per-feature
    properties was about three times larger. Problems with the routes table become
    notes instead of errors.
    """
    label = route_layer_label(routes)
    try:
        volumes = route_volume_per_edge(routes)
    except ValueError as err:
        notes = [f"Route volumes could not be computed: {err}"]
        return RouteLayer(EMPTY_ROUTE_DATA, [], label, notes)

    notes = []
    used = edges[edges["edge_id"].isin(volumes.index)]
    unknown = len(volumes) - len(used)
    if unknown:
        notes.append(f"{unknown} edge(s) used by routes are not in the edges table and not drawn.")
    if used.empty:
        return RouteLayer(EMPTY_ROUTE_DATA, [], label, notes)

    volume = volumes.reindex(used["edge_id"]).to_numpy(dtype=float)
    metric = gpd.GeoSeries(used.geometry.values, crs=edges.crs or "EPSG:4326").to_crs(METRIC_CRS)
    headings = compass_headings(metric.to_numpy())
    shifted = shift_right(metric.simplify(SIMPLIFY_M).to_numpy(), ROUTE_OFFSET_M)
    lines = gpd.GeoSeries(shifted, crs=METRIC_CRS).to_crs("EPSG:4326").to_numpy()
    steps = volume_levels(volume)

    rounded = np.round(volume, 1)
    data = {
        "id": used["edge_id"].astype(str).tolist(),
        "volume": [int(v) if v.is_integer() else v for v in rounded.tolist()],
        "heading": headings.tolist(),
        "lane": used["has_dedicated_lane"].to_numpy(dtype=int).tolist(),
        "step": steps.tolist(),
        "coords": _flat_coords(lines),
    }
    trips = (
        f"{_volume_text(volume.min())} trips"
        if volume.max() == volume.min()
        else f"{_volume_text(volume.min())} → {_volume_text(volume.max())} trips"
    )
    legend = [(_gradient_swatch(ROUTE_COLORS), trips)]
    return RouteLayer(json.dumps(data, separators=(",", ":")), legend, label, notes, len(used))


def stations_geojson(stations: pd.DataFrame) -> dict:
    """Stations as GeoJSON points with ``station_id`` and ``name``."""
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"station_id": str(station_id), "name": str(name)},
                "geometry": {"type": "Point", "coordinates": [float(lon), float(lat)]},
            }
            for station_id, name, lat, lon in zip(
                stations["station_id"], stations["name"], stations["lat"], stations["lon"]
            )
        ],
    }


def map_bounds(
    stations: pd.DataFrame | None, edges: gpd.GeoDataFrame | None
) -> list[list[float]] | None:
    """South-west and north-east corners covering every station and edge, or None."""
    lats: list[float] = []
    lons: list[float] = []
    if stations is not None and not stations.empty:
        lats += [float(stations["lat"].min()), float(stations["lat"].max())]
        lons += [float(stations["lon"].min()), float(stations["lon"].max())]
    if edges is not None and not edges.empty:
        lonlat = edges if edges.crs is None else edges.to_crs("EPSG:4326")
        min_lon, min_lat, max_lon, max_lat = lonlat.total_bounds
        lats += [float(min_lat), float(max_lat)]
        lons += [float(min_lon), float(max_lon)]
    if not lats:
        return None
    return [[min(lats), min(lons)], [max(lats), max(lons)]]


def population_opacity(people: float, max_people: float) -> float:
    """Fill opacity for one population cell, from 0 (nobody lives there) to the maximum.

    A linear ramp in people, so the darkest cells are the ones with the most people.
    """
    if max_people <= 0:
        return 0.0
    return min(POPULATION_MAX_OPACITY, POPULATION_MAX_OPACITY * max(0.0, people) / max_people)


# ---------------------------------------------------------------- legend


def _line_swatch(color: str, weight: float) -> str:
    return (
        f'<span style="display:inline-block;width:22px;border-top:{weight}px solid {color};'
        'vertical-align:middle"></span>'
    )


def _arrow_swatch(color: str) -> str:
    """A lane bar holding the arrowhead the map draws inside the lane line."""
    return (
        '<svg width="22" height="10" viewBox="0 0 22 10" aria-hidden="true">'
        f'<rect x="0" y="2.5" width="22" height="5" rx="2" fill="{LANE_COLOR}"/>'
        f'<path d="M8 2.5 L15 5 L8 7.5 Z" fill="{color}"/></svg>'
    )


def _gradient_swatch(colors: tuple[str, ...] | list[str]) -> str:
    """A bar standing for a continuous scale, from its left end to its right end."""
    return (
        '<span style="display:inline-block;width:22px;height:10px;border-radius:2px;'
        f"background:linear-gradient(to right,{','.join(colors)})"
        '"></span>'
    )


def _dot_swatch(color: str) -> str:
    return (
        '<span style="display:inline-block;width:10px;height:10px;border-radius:50%;'
        f"background:{color};border:1.5px solid #fff;box-shadow:0 0 0 1px {color};"
        'vertical-align:middle"></span>'
    )


def _fill_swatch(color: str, alphas: tuple[float, ...] = (0.0, 0.3, 0.6, 1.0)) -> str:
    """A bar of one hue at increasing opacity, for a scale drawn by fill strength."""
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    stops = [f"rgba({r},{g},{b},{alpha})" for alpha in alphas]
    return _gradient_swatch(stops)


def legend_html(entries: list[tuple[str, str]], note: str = "") -> str:
    """HTML for the map legend: one row per (swatch HTML, label) pair, then an optional note."""
    rows = "".join(
        f'<div style="display:flex;align-items:center;gap:8px;margin:3px 0">'
        f'<span style="width:22px;text-align:center">{swatch}</span>{escape(label)}</div>'
        for swatch, label in entries
    )
    note_html = (
        f'<div style="margin-top:6px;max-width:220px;color:#495057">{escape(note)}</div>'
        if note
        else ""
    )
    return (
        '<div style="background:#fff;color:#212529;padding:8px 10px;border-radius:6px;'
        'box-shadow:0 1px 4px rgba(0,0,0,.3);font:12px/1.35 system-ui,sans-serif">'
        f'<div style="font-weight:600;margin-bottom:4px">Legend</div>{rows}{note_html}</div>'
    )


class MapLegend(MacroElement):
    """A Leaflet control in the map's bottom-right corner holding :func:`legend_html`."""

    _template = Template(
        """
        {% macro script(this, kwargs) %}
        var {{ this.get_name() }} = L.control({position: "bottomright"});
        {{ this.get_name() }}.onAdd = function () {
            var div = L.DomUtil.create("div");
            div.innerHTML = {{ this.html|tojson }};
            L.DomEvent.disableScrollPropagation(div);
            return div;
        };
        {{ this.get_name() }}.addTo({{ this._parent.get_name() }});
        {% endmacro %}
        """
    )

    def __init__(self, html: str, labels: list[str] | None = None) -> None:
        super().__init__()
        self._name = "MapLegend"
        self.html = html
        # The rows in order, so a second map can leave out what this legend already says.
        self.labels = list(labels or [])


class _InlineDataLayer(MacroElement):
    """A layer whose (possibly multi-megabyte) JSON text is written into the page as is.

    ``folium.GeoJson`` would parse and re-serialise it on every Streamlit rerun, which
    takes seconds for a city-wide network.
    """

    def render(self, **kwargs) -> None:
        # MacroElement.render wraps the finished script in a new Jinja template, which
        # means re-parsing megabytes of coordinates on every rerun. Insert it as data.
        script = Element("{{ this.code }}")
        script.code = self._template.module.script(self, kwargs)
        self.get_root().script.add_child(script, name=self.get_name())


class LaneStatusLayer(_InlineDataLayer):
    """One Leaflet GeoJSON layer with every directed edge, coloured by lane status.

    Takes the text from :func:`lane_status_geojson`. The layer does not react to the
    mouse: checking 100,000+ lines on every mouse move makes the map lag.
    """

    _template = Template(
        """
        {% macro script(this, kwargs) %}
        var {{ this.get_name() }} = L.geoJson({{ this.geojson }}, {
            style: {{ this.style }},
            interactive: false
        }).addTo({{ this._parent.get_name() }});
        {% endmacro %}
        """
    )

    def __init__(self, geojson: str, name: str = "Bike-lane status") -> None:
        super().__init__()
        self._name = "LaneStatusLayer"
        self.layer_name = name
        self.geojson = geojson
        self.style = LANE_STYLE_JS


class DirectionArrows(MacroElement):
    """One arrowhead at the midpoint of every drawn edge, pointing along travel.

    Used twice: once for the bike-lane edges and once for the corridor edges. Each
    arrowhead is a filled triangle as wide as the stroke of the line it sits in, so it
    stays inside that line. An edge whose drawn length is shorter than the glyph gets
    none: at city zoom nearly every edge is sub-pixel, and drawing their arrowheads would
    paint the line network white. Only the size depends on zoom, so the glyph set is
    rebuilt on zoom only; panning the map rebuilds nothing. The layer uses the map's own
    renderer and is added right after the lines it marks, so later layers (station
    markers, for example) paint on top of it. source is the JavaScript variable name of a
    Leaflet layer: the first layer of a GeoJSON layer, or with group set, every child
    line of a FeatureGroup.
    """

    _template = Template(
        """
        {% macro script(this, kwargs) %}
        (function () {
            var map = {{ this._parent.get_name() }};
            var source = {{ this.source }};
            if (!source) return;
            var parts = [];
            if ({{ 'true' if this.group else 'false' }}) {
                source.eachLayer(function (line) { parts.push(line.getLatLngs()); });
            } else {
                var first = source.getLayers ? source.getLayers()[0] : null;
                if (!first) return;
                parts = first.getLatLngs();
                if (!Array.isArray(parts[0])) parts = [parts];  // one line, not a list
            }
            parts = parts.filter(function (part) { return part.length > 1; });
            if (!parts.length) return;
            var size = {{ this.size }}, half = {{ this.width }} / 2, back = size / 2;
            // The map's own renderer, added right after the lines it marks, so later
            // layers (station markers, for example) draw on top of the arrows.
            var arrows = L.polygon([], {
                stroke: false,
                fill: true,
                fillColor: {{ this.color|tojson }},
                fillOpacity: 0.9,
                interactive: false,
                smoothFactor: 0
            }).addTo(map);
            // One arrowhead per edge, in the middle of it. Rebuilt only when the zoom
            // changes, because only the screen size of the glyph depends on it.
            var redraw = function () {
                var deg = 360 / (256 * Math.pow(2, map.getZoom())), out = [];
                for (var i = 0; i < parts.length; i++) {
                    var part = parts[i], kx = Math.cos(part[0].lat * Math.PI / 180);
                    var total = 0, walked = 0, mid = null, ux = 0, uy = 0, j;
                    for (j = 1; j < part.length; j++) {
                        total += Math.hypot(
                            (part[j].lng - part[j - 1].lng) * kx, part[j].lat - part[j - 1].lat
                        );
                    }
                    // The glyph has to fit inside the edge. Shorter edges are sub-pixel at
                    // this zoom, and drawing their arrowheads would wash out the line.
                    if (total / (deg * kx) < size) continue;
                    for (j = 1; j < part.length; j++) {
                        var ax = part[j - 1].lng * kx, ay = part[j - 1].lat;
                        var bx = part[j].lng * kx, by = part[j].lat;
                        var d = Math.hypot(bx - ax, by - ay);
                        if (d && !mid && walked + d >= total / 2) {
                            var t = (total / 2 - walked) / d;
                            mid = [ay + (by - ay) * t, part[j - 1].lng + (part[j].lng - part[j - 1].lng) * t];
                            ux = (bx - ax) / d;
                            uy = (ay - by) / d;  // screen y grows southwards
                        }
                        walked += d;
                    }
                    if (!mid) continue;
                    var length = Math.hypot(ux, uy);
                    ux /= length;
                    uy /= length;
                    var nx = -uy * half, ny = ux * half;
                    var apexX = ux * back, apexY = uy * back;
                    var dLng = deg, dLat = deg * kx;
                    out.push([[
                        [mid[0] - apexY * dLat, mid[1] + apexX * dLng],
                        [mid[0] + (apexY - ny) * dLat, mid[1] - (apexX - nx) * dLng],
                        [mid[0] + (apexY + ny) * dLat, mid[1] - (apexX + nx) * dLng]
                    ]]);
                }
                arrows.setLatLngs(out);
            };
            map.on("zoomend", redraw);
            redraw();
        })();
        {% endmacro %}
        """
    )

    def __init__(
        self,
        source: str,
        *,
        width: float,
        size: float,
        name: str,
        group: bool = False,
    ) -> None:
        super().__init__()
        self._name = "DirectionArrows"
        self.layer_name = name
        self.source = source
        self.group = group
        self.color = LANE_ARROW_COLOR
        self.size = size
        # As wide as the line's stroke, so the arrowhead sits inside the line.
        self.width = width


class StationMarkerCap(MacroElement):
    """Shrink existing-station markers when zoomed out.

    Leaflet circle markers take their radius in screen pixels, so the street-zoom size
    covers the whole city when zoomed out. The radius ramps linearly between
    small_zoom and full_zoom, clamped at min_radius and radius. It is applied on zoom
    only, so panning changes nothing, and the white border thins with the dot so a small
    marker still shows its fill. The proposed-station layer is a separate object and is
    not touched.
    """

    _template = Template(
        """
        {% macro script(this, kwargs) %}
        (function () {
            var map = {{ this._parent.get_name() }};
            var markers = [];
            {{ this.source }}.eachLayer(function (marker) {
                if (marker.setRadius) markers.push(marker);
            });
            var resize = function () {
                var zoom = map.getZoom();
                var radius = Math.max({{ this.min_radius }}, Math.min({{ this.radius }},
                    {{ this.min_radius }} + (zoom - {{ this.small_zoom }}) * {{ this.step }}));
                var weight = Math.max(0.5, radius / 4);
                for (var i = 0; i < markers.length; i++) {
                    markers[i].setRadius(radius);
                    markers[i].setStyle({weight: weight});
                }
            };
            map.on("zoomend", resize);
            resize();
        })();
        {% endmacro %}
        """
    )

    def __init__(
        self,
        source: str,
        *,
        radius: float,
        min_radius: float,
        small_zoom: int,
        full_zoom: int,
        name: str = "Existing station markers",
    ) -> None:
        super().__init__()
        self._name = "StationMarkerCap"
        self.layer_name = name
        self.source = source
        self.radius = radius
        self.min_radius = min_radius
        self.small_zoom = small_zoom
        self.full_zoom = full_zoom
        self.step = (
            (radius - min_radius) / (full_zoom - small_zoom) if full_zoom != small_zoom else 0.0
        )


class RouteVolumeLayer(_InlineDataLayer):
    """Route volume per directed edge, from :func:`route_volume_layer`.

    Colour and width come from the edge's place on the volume scale, and hovering shows
    the layer label (synthetic or observed), edge ID, direction, volume and lane status.
    The tooltip text is built only when hovered, so the page carries no per-edge text.
    """

    _template = Template(
        """
        {% macro script(this, kwargs) %}
        var {{ this.get_name() }} = (function () {
            var d = {{ this.data }};
            var colors = {{ this.colors|tojson }}, weights = {{ this.weights|tojson }};
            var label = {{ this.label|tojson }};
            var esc = function (s) {
                return String(s).replace(/[&<>"']/g, function (c) {
                    return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c];
                });
            };
            var tooltip = function (line) {
                var i = line.bubiIndex, id = String(d.id[i]), parts = id.split("-");
                var nodes = parts.length === 3 ? "node " + parts[0] + " → " + parts[1] + ", " : "";
                return "<b>" + esc(label) + "</b><br>" +
                    "Edge " + esc(id) + "<br>" +
                    "Direction: " + esc(nodes + "heading " + d.heading[i]) + "<br>" +
                    "Trips: " + esc(d.volume[i].toLocaleString()) + "<br>" +
                    "Bike lane in this direction: " + (d.lane[i] ? "yes" : "no");
            };
            var group = L.featureGroup();
            for (var i = 0; i < d.id.length; i++) {
                var c = d.coords[i], points = [];
                for (var j = 0; j < c.length; j += 2) points.push([c[j + 1], c[j]]);
                var line = L.polyline(points, {
                    color: colors[d.step[i]], weight: weights[d.step[i]], opacity: 0.85
                });
                line.bubiIndex = i;
                line.bindTooltip(tooltip, {sticky: true});
                group.addLayer(line);
            }
            return group;
        })().addTo({{ this._parent.get_name() }});
        {% endmacro %}
        """
    )

    def __init__(self, layer: RouteLayer, name: str = "Route volume") -> None:
        super().__init__()
        self._name = "RouteVolumeLayer"
        self.layer_name = name
        self.data = layer.data
        self.label = layer.label
        self.colors = list(ROUTE_COLORS)
        self.weights = list(ROUTE_WEIGHTS)


# ---------------------------------------------------------------- map


def _blocked_table_note(data: DashboardData, table_name: str) -> str:
    if table_name in data.table_errors:
        return data.table_errors[table_name]
    return missing_table_message(table_name, data.paths.get(table_name))


def build_map(
    data: DashboardData,
    settings: Settings,
    lane_geojson: str | None = None,
    route_layer: RouteLayer | None = None,
    summary: ScenarioSummary | None = None,
    robustness_style: bool = False,
    skip_legend: set[str] | None = None,
) -> tuple[folium.Map, list[str]]:
    """Draw the enabled layers. Returns the map and notes about anything not drawn.

    ``lane_geojson`` is the output of :func:`lane_status_geojson` and ``route_layer`` of
    :func:`route_volume_layer` for ``settings.scenario``; pass cached copies to avoid
    rebuilding them. ``summary`` supplies the difference layers and robust labels, so
    every scenario draws from the same state object. ``robustness_style`` colours
    corridors by their robust or station-dependent label instead of the gap colour.
    ``skip_legend`` drops legend rows with those labels, for a small map that reuses the
    main map's legend. The map opens zoomed to every station and edge.
    """
    notes: list[str] = []
    legend: list[tuple[str, str]] = []
    stations = data.get("stations")
    edges = data.get("edges")
    scenario = settings.scenario
    diff_active = settings.show_diff and scenario != "baseline"

    # Canvas draws tens of thousands of lines much faster than one SVG element per line.
    fmap = folium.Map(
        location=BUDAPEST_CENTER, zoom_start=12, prefer_canvas=True, **BASEMAPS[settings.basemap]
    )
    bounds = map_bounds(stations, edges)
    if bounds is not None:
        fmap.fit_bounds(bounds)

    population = data.get("population")
    if settings.show_population:
        if population is None:
            notes.append(f"Population layer blocked: {_blocked_table_note(data, 'population')}")
        elif not population.empty:
            layer = folium.FeatureGroup(name="Population (H3)")
            max_pop = float(population["population"].max()) or 1.0
            skipped = 0
            for _, row in population.iterrows():
                if cell_center(row["cell_id"]) is None:
                    skipped += 1
                    continue
                opacity = population_opacity(row["population"], max_pop)
                if opacity <= 0:
                    continue  # nobody lives here, so the cell would be invisible anyway
                folium.Polygon(
                    locations=h3.cell_to_boundary(row["cell_id"]),
                    color=POPULATION_COLOR,
                    weight=0.5,
                    opacity=opacity,
                    fill=True,
                    fill_opacity=opacity,
                    tooltip=f"Population: {row['population']:.0f}",
                ).add_to(layer)
            layer.add_to(fmap)
            swatch = _fill_swatch(POPULATION_COLOR, (0.05, 0.35, 0.65, POPULATION_MAX_OPACITY))
            legend.append((swatch, "Population (darker = more people)"))
            if skipped:
                notes.append(
                    f"{skipped} population cell(s) have an invalid H3 id and are not drawn."
                )

    if settings.show_lanes and not edges.empty:
        geojson = lane_geojson if lane_geojson is not None else lane_status_geojson(edges)
        lane_layer = LaneStatusLayer(geojson)
        fmap.add_child(lane_layer)
        # After the lane layer: the arrows read its parsed geometry from the page.
        fmap.add_child(
            DirectionArrows(
                lane_layer.get_name(),
                width=LANE_WEIGHT,
                size=LANE_ARROW_SIZE_PX,
                name="Bike-lane direction arrows",
            )
        )
        legend.append((_arrow_swatch(LANE_ARROW_COLOR), "Bike lane in this direction"))

    routes_table = data.get("routes")
    routes = for_scenario(routes_table, scenario)
    route_shown = False
    if settings.show_routes:
        if routes_table is None:
            notes.append(f"Route layer blocked: {_blocked_table_note(data, 'routes')}")
        elif not routes.empty:
            if route_layer is None:
                route_layer = route_volume_layer(edges, routes)
            notes.extend(route_layer.notes)
            if route_layer.legend:
                fmap.add_child(RouteVolumeLayer(route_layer))
                legend.extend(route_layer.legend)
                route_shown = True

    corridors_table = data.get("corridors")
    corridors = for_scenario(corridors_table, scenario)
    if settings.show_corridors:
        if corridors_table is None:
            notes.append(f"Corridors layer blocked: {_blocked_table_note(data, 'corridors')}")
        elif not corridors.empty:
            if diff_active and summary is not None:
                top = summary.new_corridors.get(scenario, corridors.iloc[0:0])
                layer_name = f"New corridors vs baseline ({len(top)})"
            else:
                top = corridors.sort_values("rank").head(settings.top_n)
                layer_name = "Top corridors"

            if top.empty:
                notes.append(f"No corridors in `{scenario}` are absent from the baseline top-k.")
            else:
                layer = folium.FeatureGroup(name=layer_name)
                wanted = {edge_id for value in top["edge_ids"] for edge_id in as_id_list(value)}
                edges_by_id = edges[edges["edge_id"].isin(wanted)].set_index("edge_id")
                robust_shown = dependent_shown = False
                for _, corridor in top.iterrows():
                    corridor_id = str(corridor["corridor_id"])
                    label = (
                        summary.corridor_labels.get((scenario, corridor_id))
                        if summary is not None
                        else None
                    )
                    if robustness_style and scenario != "baseline":
                        dash_array = None if label == LABEL_ROBUST else "8, 6"
                        color = ROBUST_COLOR if label == LABEL_ROBUST else STATION_DEPENDENT_COLOR
                        robust_shown = robust_shown or label == LABEL_ROBUST
                        dependent_shown = dependent_shown or label != LABEL_ROBUST
                    elif diff_active:
                        color, dash_array = DIFF_CORRIDOR_COLOR, None
                    else:
                        color, dash_array = GAP_COLOR, None

                    for edge_id in as_id_list(corridor["edge_ids"]):
                        if edge_id not in edges_by_id.index:
                            notes.append(f"Corridor {corridor_id} uses unknown edge `{edge_id}`.")
                            continue
                        label_text = f" · {label}" if label else ""
                        folium.PolyLine(
                            offset_line(list(edges_by_id.loc[edge_id].geometry.coords)),
                            color=color,
                            weight=CORRIDOR_WEIGHT,
                            opacity=0.9,
                            dash_array=dash_array,
                            tooltip=(
                                f"Corridor {corridor_id} · scenario {scenario} · "
                                f"rank {corridor['rank']} · edge {edge_id} · "
                                f"score {corridor['score']:.0f}{label_text}"
                            ),
                        ).add_to(layer)
                layer.add_to(fmap)
                fmap.add_child(
                    DirectionArrows(
                        layer.get_name(),
                        width=CORRIDOR_WEIGHT,
                        size=CORRIDOR_ARROW_SIZE_PX,
                        name="Corridor direction arrows",
                        group=True,
                    )
                )
                if robustness_style and scenario != "baseline":
                    if robust_shown:
                        legend.append(
                            (_line_swatch(ROBUST_COLOR, 6), "Robust corridor (top-k in all 3)")
                        )
                    if dependent_shown:
                        legend.append(
                            (
                                _line_swatch(STATION_DEPENDENT_COLOR, 6),
                                "Station-dependent corridor",
                            )
                        )
                elif diff_active:
                    legend.append(
                        (
                            _line_swatch(DIFF_CORRIDOR_COLOR, 6),
                            f"New corridor vs baseline ({len(top)})",
                        )
                    )
                else:
                    legend.append((_line_swatch(GAP_COLOR, 6), "Priority corridor (missing lane)"))

    if settings.show_stations and not stations.empty:
        # One GeoJSON layer: a separate Folium marker per station adds about 1 s per rerun
        # for Budapest's ~700 stations. The marker starts at the smallest radius; the cap
        # layer below raises it to the size the current zoom calls for.
        station_layer = folium.GeoJson(
            stations_geojson(stations),
            name="Existing stations",
            marker=folium.CircleMarker(
                radius=STATION_MIN_RADIUS,
                color="#ffffff",
                weight=1.5,
                fill=True,
                fill_color=STATION_COLOR,
                fill_opacity=0.95,
            ),
            tooltip=folium.GeoJsonTooltip(fields=["name", "station_id"], aliases=["Station", "ID"]),
        )
        station_layer.add_to(fmap)
        fmap.add_child(
            StationMarkerCap(
                station_layer.get_name(),
                radius=STATION_RADIUS,
                min_radius=STATION_MIN_RADIUS,
                small_zoom=STATION_SMALL_ZOOM,
                full_zoom=STATION_FULL_ZOOM,
            )
        )
        legend.append((_dot_swatch(STATION_COLOR), "Existing station"))

    candidates_table = data.get("station_candidates")
    candidates = proposed_stations(data, scenario)
    if settings.show_proposed:
        if candidates_table is None and scenario != "baseline":
            notes.append(
                f"Proposed stations layer blocked: {_blocked_table_note(data, 'station_candidates')}"
            )
        elif not candidates.empty:
            layer_name = "New proposed stations" if diff_active else "Proposed stations"
            marker_color = DIFF_CORRIDOR_COLOR if diff_active else PROPOSED_COLOR
            layer = folium.FeatureGroup(name=layer_name)
            skipped = 0
            for _, row in candidates.iterrows():
                center = cell_center(row["cell_id"])
                if center is None:
                    skipped += 1
                    continue
                prefix = "new: proposed" if diff_active else "Proposed"
                folium.CircleMarker(
                    location=center,
                    radius=8,
                    color="#ffffff",
                    weight=1.5,
                    fill=True,
                    fill_color=marker_color,
                    fill_opacity=0.95,
                    tooltip=(
                        f"{prefix} {row['cell_id']} · rank {row['rank']} · "
                        f"population {row['population']:.0f} · score {row['score']:.2f}"
                    ),
                ).add_to(layer)
            layer.add_to(fmap)
            legend_label = (
                "new: proposed station (diff vs baseline)"
                if diff_active
                else "Proposed station (H3 cell centre)"
            )
            legend.append((_dot_swatch(marker_color), legend_label))
            if skipped:
                notes.append(
                    f"{skipped} proposed station(s) have an invalid H3 id and are not drawn."
                )

    if skip_legend:
        legend = [entry for entry in legend if entry[1] not in skip_legend]
    if legend:
        note = []
        if settings.show_lanes or route_shown:
            note.append(
                "Each direction of a street is drawn on the right-hand side of travel, so a "
                "two-way street shows two lines. Arrows point in the direction of travel."
            )
        if route_shown:
            note.append(f"Route volume, darker and wider = more trips. {route_layer.label}.")
        fmap.add_child(MapLegend(legend_html(legend, " ".join(note)), [row[1] for row in legend]))
    return fmap, notes


def legend_labels(fmap: folium.Map) -> set[str]:
    """Labels already written to this map's legend, or nothing when it has none."""
    legends = [child for child in fmap._children.values() if isinstance(child, MapLegend)]
    return set(legends[0].labels) if legends else set()


# ---------------------------------------------------------------- page sections


def render_header(data: DashboardData | None) -> None:
    left, right = st.columns([3, 1])
    left.title("🚲 MOL Bubi Bike-Lane & Station Recommendation Tool")
    if data is None:
        return
    right.warning(demo_notice_text(data))


def render_sidebar(config: dict) -> Settings:
    sidebar = st.sidebar
    sidebar.header("Scenario")
    active = config.get("scenarios", {}).get("active") or list(SCENARIOS)
    scenario = sidebar.radio(
        "Active scenario",
        options=active,
        format_func=lambda s: s,
        help="\n\n".join(f"**{s}**: {SCENARIO_HELP.get(s, '')}" for s in active),
        label_visibility="collapsed",
    )
    is_baseline = scenario == "baseline"
    show_diff = sidebar.checkbox(
        "Show difference vs baseline",
        value=False,
        disabled=is_baseline,
        help=(
            "Disabled on baseline: there is no difference to show."
            if is_baseline
            else "Draw corridors absent from the baseline top-k and label every corridor "
            "robust or station-dependent."
        ),
    )

    sidebar.divider()
    sidebar.header("Map layers")
    scoring = config.get("station_scoring", {})
    walk_coverage_m = float(scoring.get("walk_coverage_threshold_m", 350.0))
    settings = Settings(
        scenario=scenario,
        basemap=sidebar.selectbox(
            "Basemap",
            options=list(BASEMAPS),
            help="The light grey basemap makes the lane colours easier to read on a projector.",
        ),
        show_stations=sidebar.checkbox("Existing stations", value=True),
        show_proposed=sidebar.checkbox("Proposed stations", value=True),
        show_population=sidebar.checkbox("Population (H3 cells)", value=False),
        show_lanes=sidebar.checkbox("Bike-lane coverage", value=True),
        show_routes=sidebar.checkbox("Synthetic routes", value=False),
        show_corridors=sidebar.checkbox("Top corridors", value=True),
        top_n=sidebar.slider("Top corridors to show", min_value=1, max_value=50, value=10),
        show_diff=show_diff and not is_baseline,
        walk_coverage_m=walk_coverage_m,
    )

    sidebar.divider()
    sidebar.header("Run parameters")
    sidebar.caption("Read-only, from `config/default_config.yaml`")
    spatial = config.get("spatial", {})
    network = config.get("network", {})
    project = config.get("project", {})
    sidebar.markdown(
        f"- Walk coverage: {scoring.get('walk_coverage_threshold_m', '–')} m\n"
        f"- Proposed stations N: {scoring.get('candidate_n', '–')}\n"
        f"- Min spacing: {scoring.get('min_spacing_m', '–')} m\n"
        f"- Seed: {project.get('random_seed', '–')} · H3 res {spatial.get('h3_resolution', '–')}\n"
        f"- OSM graph: {network.get('frozen_graph_version', '–')}"
    )
    return settings


def render_metrics(data: DashboardData, scenario: str, summary: ScenarioSummary) -> None:
    stations = data.get("stations")
    row = summary.metrics.set_index("scenario").loc[scenario]
    newly_served = float(row["newly served people (M1)"])
    corridor_km = float(row["corridor km"])
    trips = float(row["synthetic trips"])
    new_corridors = int(row["new corridors vs baseline"])

    c1, c2, c3, c4 = st.columns(4)
    c1.metric(
        "Stations (existing + proposed)",
        f"{len(stations)} + {int(row['proposed stations'])}",
    )
    c2.metric(
        "Newly served population (M1)",
        f"{newly_served:,.0f}",
        help=f"Residents within {summary.walk_coverage_m:g} m of a proposed station and "
        "outside existing station catchment (straight-line, design decision D15).",
    )
    c3.metric(
        "Corridor km without a lane",
        f"{corridor_km:.2f} km",
        delta=(f"{new_corridors} new vs baseline" if scenario != "baseline" else None),
    )
    c4.metric("Synthetic trips", f"{trips:,.0f}" if trips > 0 else "–")


def render_scenario_comparison(
    data: DashboardData,
    settings: Settings,
    summary: ScenarioSummary,
    skip_legend: set[str] | None = None,
) -> None:
    st.subheader("Scenario comparison")
    st.caption(
        "One map per scenario with the layers selected in the sidebar, except the street "
        "network, route volume and population. The street network and population are the "
        "same in every scenario; drawing any of the three four times would slow the page "
        "down, so they appear on the main map only. Every number below comes from one "
        "comparison state object, so switching scenario cannot leave a layer from the "
        "previous one on screen. Legend rows the main map already shows are left out."
    )
    diff_on = settings.show_diff and settings.scenario != "baseline"
    timings = []
    for column, scenario in zip(st.columns(len(SCENARIOS)), SCENARIOS):
        with column:
            started = time.perf_counter()
            fmap, _ = build_map(
                data,
                replace(
                    settings,
                    scenario=scenario,
                    show_lanes=False,
                    show_routes=False,
                    show_population=False,
                ),
                summary=summary,
                robustness_style=diff_on,
                skip_legend=skip_legend,
            )
            elapsed = time.perf_counter() - started
            timings.append(f"`{scenario}`: {elapsed:.2f} s")
            st.markdown(f"**{scenario}** · prepared in {elapsed:.2f} s")
            st_folium(
                fmap,
                height=300,
                use_container_width=True,
                returned_objects=[],
                key=f"comparison_map_{scenario}_{int(diff_on)}",
            )
    st.caption("Scenario map load time — " + " · ".join(timings))

    if diff_on:
        new_count = len(summary.new_corridors.get(settings.scenario, pd.DataFrame()))
        st.caption(
            f"Difference vs baseline: {new_count} corridor(s) in `{settings.scenario}` "
            "are absent from the baseline top-k."
        )

    display = summary.metrics.copy()
    display["synthetic trips"] = display["synthetic trips"].map(lambda v: f"{v:,.0f}")
    display["newly served people (M1)"] = display["newly served people (M1)"].map(
        lambda v: f"{v:,.0f}"
    )
    for column in (
        "corridor km",
        "demand per newly served person (M11)",
        "newly served per corridor km (M6)",
        "robust top-k edge share (M13)",
    ):
        display[column] = display[column].map(lambda v: "–" if pd.isna(v) else f"{v:g}")
    st.dataframe(display, hide_index=True, width="stretch")
    for note in summary.notes:
        st.caption(f"⚠️ {note}")


def export_labels(data: DashboardData | None, scenario: str) -> tuple[str, str]:
    """Return ``(demo_notice, synthetic_label)`` attached to every export."""
    demo_notice = demo_notice_text(data) if data is not None else "Synthetic demo data (D5)"
    routes = for_scenario(data.get("routes"), scenario) if data is not None else pd.DataFrame()
    return demo_notice, route_layer_label(routes)


def export_csv(
    table: pd.DataFrame,
    *,
    demo_notice: str | None = None,
    synthetic_label: str | None = None,
) -> bytes:
    """A table as UTF-8 CSV for download.

    ``edge_ids`` is written as a JSON array, the contract's string form. A list read
    back from Parquet is a NumPy array, and pandas would otherwise write it as
    ``['a-b-0' 'b-c-0']``, which spreadsheets and other tools cannot parse.
    When ``demo_notice`` or ``synthetic_label`` is given, it is attached as a
    plain CSV column on every row so demo notices survive outside the app.
    """
    out = table.copy()
    if "edge_ids" in out:
        out = out.assign(edge_ids=out["edge_ids"].map(lambda v: json.dumps(as_id_list(v))))
    if demo_notice is not None:
        out["demo_notice"] = demo_notice
    if synthetic_label is not None:
        out["synthetic_label"] = synthetic_label
    return out.to_csv(index=False).encode("utf-8")


def corridors_export_csv(
    corridors: pd.DataFrame,
    scenario: str,
    *,
    demo_notice: str = "Synthetic demo data (D5)",
    synthetic_label: str = "Synthetic demo data (D5): not observed cycling",
) -> bytes:
    """Validate ``corridors`` against ``CorridorsSchema`` and export one scenario as CSV."""
    validated = CorridorsSchema.validate(corridors)
    filtered = validated[validated["scenario"] == scenario].sort_values("rank")
    return export_csv(filtered, demo_notice=demo_notice, synthetic_label=synthetic_label)


def station_candidates_export_csv(
    candidates: pd.DataFrame,
    scenario: str,
    *,
    demo_notice: str = "Synthetic demo data (D5)",
    synthetic_label: str = "Synthetic demo data (D5): not observed cycling",
) -> bytes:
    """Validate ``candidates`` against ``StationCandidatesSchema`` and export one scenario as CSV."""
    validated = StationCandidatesSchema.validate(candidates)
    filtered = validated[validated["scenario"] == scenario].sort_values("rank", na_position="last")
    return export_csv(filtered, demo_notice=demo_notice, synthetic_label=synthetic_label)


def _geojson_collection(
    features: list[dict], scenario: str, demo_notice: str, synthetic_label: str
) -> bytes:
    collection = {
        "type": "FeatureCollection",
        "metadata": {
            "scenario": scenario,
            "demo_notice": demo_notice,
            "synthetic_label": synthetic_label,
        },
        "features": features,
    }
    return json.dumps(collection, indent=2).encode("utf-8")


def _corridor_geometry_and_length(
    edge_ids: list[str], edges_by_id: gpd.GeoDataFrame
) -> tuple[dict | None, float]:
    geoms = []
    total_length_m = 0.0
    for edge_id in edge_ids:
        if edges_by_id.empty or edge_id not in edges_by_id.index:
            continue
        edge_row = edges_by_id.loc[edge_id]
        if isinstance(edge_row, pd.DataFrame):
            edge_row = edge_row.iloc[0]
        geoms.append(edge_row.geometry)
        total_length_m += float(edge_row["length_m"])
    if not geoms:
        return None, total_length_m
    geom = geoms[0] if len(geoms) == 1 else shapely.line_merge(shapely.MultiLineString(geoms))
    return json.loads(shapely.to_geojson(geom)), total_length_m


def corridors_geojson(
    corridors: pd.DataFrame,
    edges: gpd.GeoDataFrame,
    scenario: str,
    *,
    demo_notice: str = "Synthetic demo data (D5)",
    synthetic_label: str = "Synthetic demo data (D5): not observed cycling",
) -> bytes:
    """Validate ``corridors`` and export one scenario as RFC 7946 GeoJSON bytes."""
    validated = CorridorsSchema.validate(corridors)
    filtered = validated[validated["scenario"] == scenario].sort_values("rank")
    edges_wgs84 = (
        edges
        if edges.crs is None or edges.crs.to_string() == "EPSG:4326"
        else edges.to_crs("EPSG:4326")
    )
    if edges_wgs84.empty:
        edges_by_id = edges_wgs84
    else:
        needed = {edge_id for value in filtered["edge_ids"] for edge_id in as_id_list(value)}
        edges_by_id = edges_wgs84[edges_wgs84["edge_id"].isin(needed)].set_index("edge_id")

    features = []
    for _, row in filtered.iterrows():
        edge_ids = as_id_list(row["edge_ids"])
        geometry, total_length_m = _corridor_geometry_and_length(edge_ids, edges_by_id)
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "scenario": str(row["scenario"]),
                    "corridor_id": str(row["corridor_id"]),
                    "rank": int(row["rank"]),
                    "score": float(row["score"]),
                    "edge_ids": json.dumps(edge_ids),
                    "edge_count": len(edge_ids),
                    "length_m": round(total_length_m, 2),
                    "demo_notice": demo_notice,
                    "synthetic_label": synthetic_label,
                },
                "geometry": geometry,
            }
        )
    return _geojson_collection(features, scenario, demo_notice, synthetic_label)


def station_candidates_geojson(
    candidates: pd.DataFrame,
    scenario: str,
    *,
    demo_notice: str = "Synthetic demo data (D5)",
    synthetic_label: str = "Synthetic demo data (D5): not observed cycling",
) -> bytes:
    """Validate ``candidates`` and export one scenario as RFC 7946 GeoJSON bytes."""
    validated = StationCandidatesSchema.validate(candidates)
    filtered = validated[validated["scenario"] == scenario].sort_values("rank", na_position="last")

    features = []
    for _, row in filtered.iterrows():
        center = cell_center(row["cell_id"])
        geometry = (
            {"type": "Point", "coordinates": [float(center[1]), float(center[0])]}
            if center is not None
            else None
        )
        rank_val = None if pd.isna(row["rank"]) else int(row["rank"])
        conn_val = None if pd.isna(row["lane_connectivity"]) else float(row["lane_connectivity"])
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "scenario": str(row["scenario"]),
                    "cell_id": str(row["cell_id"]),
                    "station_id": f"new:{row['cell_id']}",
                    "population": float(row["population"]),
                    "lane_connectivity": conn_val,
                    "score": float(row["score"]),
                    "rank": rank_val,
                    "selected": rank_val is not None,
                    "demo_notice": demo_notice,
                    "synthetic_label": synthetic_label,
                },
                "geometry": geometry,
            }
        )
    return _geojson_collection(features, scenario, demo_notice, synthetic_label)


def _export_payloads(
    data: DashboardData, scenario: str, kind: str
) -> tuple[tuple[str, bytes, str, bytes] | None, str | None]:
    """Build ``(csv_name, csv_bytes, geojson_name, geojson_bytes)`` or a skip/blocked reason."""
    demo_notice, synthetic_label = export_labels(data, scenario)
    if kind == "corridors":
        corridors_table = data.get("corridors")
        edges_table = data.get("edges")
        if corridors_table is None:
            return None, _blocked_table_note(data, "corridors")
        if edges_table is None:
            return None, _blocked_table_note(data, "edges")
        if for_scenario(corridors_table, scenario).empty:
            return None, f"No corridors to export for scenario `{scenario}`."
        return (
            f"corridors_{scenario}.csv",
            corridors_export_csv(
                corridors_table, scenario, demo_notice=demo_notice, synthetic_label=synthetic_label
            ),
            f"corridors_{scenario}.geojson",
            corridors_geojson(
                corridors_table,
                edges_table,
                scenario,
                demo_notice=demo_notice,
                synthetic_label=synthetic_label,
            ),
        ), None

    candidates_table = data.get("station_candidates")
    if candidates_table is None:
        if scenario == "baseline":
            return None, f"No proposed stations in scenario `{scenario}`."
        return None, _blocked_table_note(data, "station_candidates")
    if for_scenario(candidates_table, scenario).empty:
        return None, f"No station candidates to export for scenario `{scenario}`."
    return (
        f"station_candidates_{scenario}.csv",
        station_candidates_export_csv(
            candidates_table, scenario, demo_notice=demo_notice, synthetic_label=synthetic_label
        ),
        f"station_candidates_{scenario}.geojson",
        station_candidates_geojson(
            candidates_table, scenario, demo_notice=demo_notice, synthetic_label=synthetic_label
        ),
    ), None


@st.cache_resource(show_spinner="Preparing exports…")
def _cached_export_payloads(
    data_dir_override: str | None, files_changed_at: float, scenario: str
) -> dict[str, tuple[tuple[str, bytes, str, bytes] | None, str | None]]:
    """Build export bytes once per data version and scenario, not once per rerun."""
    data = _cached_load(data_dir_override, files_changed_at)
    return {
        kind: _export_payloads(data, scenario, kind) for kind in ("corridors", "station_candidates")
    }


def write_scenario_exports(
    data: DashboardData,
    scenario: str,
    exports_dir: Path = EXPORTS_DIR,
) -> tuple[list[Path], list[str]]:
    """Write available CSV and GeoJSON exports for ``scenario`` under ``exports_dir``."""
    exports_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    notes: list[str] = []
    for kind, label in (("corridors", "Corridors"), ("station_candidates", "Station candidates")):
        payload, reason = _export_payloads(data, scenario, kind)
        if payload is None:
            if reason and not (
                kind == "station_candidates"
                and scenario == "baseline"
                and data.get("station_candidates") is None
            ):
                notes.append(f"{label} export skipped: {reason}" if "issue " in reason else reason)
            continue
        csv_name, csv_bytes, geojson_name, geojson_bytes = payload
        for filename, content in ((csv_name, csv_bytes), (geojson_name, geojson_bytes)):
            target = exports_dir / filename
            target.write_bytes(content)
            written.append(target)
    return written, notes


def _render_download_buttons(
    csv_container,
    geojson_container,
    payload: tuple[str, bytes, str, bytes],
    *,
    csv_label: str,
    geojson_label: str,
    key_prefix: str,
) -> None:
    csv_name, csv_bytes, geojson_name, geojson_bytes = payload
    csv_container.download_button(
        csv_label, csv_bytes, csv_name, "text/csv", key=f"{key_prefix}_csv"
    )
    geojson_container.download_button(
        geojson_label,
        geojson_bytes,
        geojson_name,
        "application/geo+json",
        key=f"{key_prefix}_geojson",
    )


def render_sidebar_exports(
    data: DashboardData,
    scenario: str,
    payloads: dict[str, tuple[tuple[str, bytes, str, bytes] | None, str | None]],
    exports_dir: Path,
) -> None:
    sidebar = st.sidebar
    sidebar.divider()
    sidebar.header("Exports")

    for kind, csv_label, geojson_label in (
        ("corridors", "📥 Corridors (CSV)", "🗺️ Corridors (GeoJSON)"),
        ("station_candidates", "📥 Station candidates (CSV)", "🗺️ Station candidates (GeoJSON)"),
    ):
        payload, reason = payloads[kind]
        if payload is not None:
            _render_download_buttons(
                sidebar,
                sidebar,
                payload,
                csv_label=csv_label,
                geojson_label=geojson_label,
                key_prefix=f"sidebar_{kind}_{scenario}",
            )
        elif data.get(kind) is None and not (
            kind == "station_candidates" and scenario == "baseline"
        ):
            sidebar.warning(reason)
        elif reason:
            sidebar.caption(reason)

    if sidebar.button("💾 Save exports to outputs/exports/", key=f"save_exports_{scenario}"):
        written, notes = write_scenario_exports(data, scenario, exports_dir)
        if written:
            sidebar.success("Saved: " + ", ".join(p.name for p in written))
        for note in notes:
            sidebar.info(note)


def render_tables(
    data: DashboardData,
    scenario: str,
    payloads: dict[str, tuple[tuple[str, bytes, str, bytes] | None, str | None]],
    summary: ScenarioSummary,
    exports_dir: Path = EXPORTS_DIR,
) -> None:
    corridors_table = data.get("corridors")
    candidates_table = data.get("station_candidates")
    corridors = for_scenario(corridors_table, scenario)
    candidates = for_scenario(candidates_table, scenario)
    tab1, tab2, tab3 = st.tabs(["Top corridors", "Station candidates", "Methodology & limitations"])

    with tab1:
        payload, reason = payloads["corridors"]
        if corridors_table is None:
            st.warning(reason)
        elif corridors.empty:
            st.write("No corridors for this scenario.")
        else:
            table = corridors.sort_values("rank").copy()
            table["robustness"] = table["corridor_id"].map(
                lambda cid: summary.corridor_labels.get(
                    (scenario, str(cid)), LABEL_STATION_DEPENDENT
                )
            )
            st.dataframe(table, hide_index=True, width="stretch")
            col_csv, col_geojson = st.columns(2)
            _render_download_buttons(
                col_csv,
                col_geojson,
                payload,
                csv_label="📥 Export corridors (CSV)",
                geojson_label="🗺️ Export corridors (GeoJSON)",
                key_prefix=f"tab_corridors_{scenario}",
            )

    with tab2:
        payload, reason = payloads["station_candidates"]
        if candidates_table is None:
            if scenario == "baseline":
                st.write("No proposed stations in this scenario.")
            else:
                st.warning(reason)
        elif candidates.empty:
            st.write("No proposed stations in this scenario.")
        else:
            st.caption("Candidates without a rank were not selected as new stations.")
            st.dataframe(
                candidates.sort_values("rank", na_position="last"),
                hide_index=True,
                width="stretch",
            )
            col_csv, col_geojson = st.columns(2)
            _render_download_buttons(
                col_csv,
                col_geojson,
                payload,
                csv_label="📥 Export station candidates (CSV)",
                geojson_label="🗺️ Export station candidates (GeoJSON)",
                key_prefix=f"tab_candidates_{scenario}",
            )

    with tab3:
        st.markdown(
            "- Synthetic trips, routes and corridor rankings are an algorithm demonstration, "
            "not evidence of real cyclist behaviour (D5).\n"
            "- Demand is driven by population only, with no time-of-day effects (D8).\n"
            "- Routing prefers flat and downhill roads and ignores traffic and existing lanes (D2).\n"
            "- Station scores ignore legal, land-use and construction feasibility (D4).\n"
            "- Scenario results are a comparison, not a forecast.\n\n"
            "The full methodology appendix is added in week 6."
        )


# ---------------------------------------------------------------- entry point


def main() -> None:
    st.set_page_config(
        page_title="MOL Bubi Bike-Lane & Station Recommender",
        page_icon="🚲",
        layout="wide",
    )
    try:
        config = load_config()
    except DashboardDataError as err:
        st.warning(str(err))
        config = {}
    settings = render_sidebar(config)
    exports_dir = resolve_exports_dir(config)

    cache_key = (os.environ.get(DATA_DIR_ENV), _latest_change())
    try:
        data = _cached_load(*cache_key)
    except DashboardDataError as err:
        render_header(None)
        st.error(f"**The dashboard cannot start because of a data problem.**\n\n{err}")
        st.stop()

    summary = _cached_summary(*cache_key, settings.walk_coverage_m)
    payloads = _cached_export_payloads(*cache_key, settings.scenario)
    render_sidebar_exports(data, settings.scenario, payloads, exports_dir)
    render_header(data)
    for warning in data.warnings:
        st.warning(warning)

    render_metrics(data, settings.scenario, summary)

    started = time.perf_counter()
    lane_geojson = _cached_lane_geojson(*cache_key) if settings.show_lanes else None
    route_layer = (
        _cached_route_layer(*cache_key, settings.scenario) if settings.show_routes else None
    )
    fmap, notes = build_map(data, settings, lane_geojson, route_layer, summary=summary)
    st_folium(
        fmap,
        height=560,
        use_container_width=True,
        returned_objects=[],
        key=f"main_map_{settings.scenario}_{int(settings.show_diff)}",
    )
    st.caption(
        f"{len(data.get('edges')):,} directed street edges · map prepared on the server in "
        f"{time.perf_counter() - started:.1f} s (the browser needs extra time to draw it)."
    )
    if settings.show_diff and settings.scenario != "baseline":
        new_count = len(summary.new_corridors.get(settings.scenario, pd.DataFrame()))
        st.caption(
            f"Difference vs baseline: {new_count} corridor(s) in `{settings.scenario}` are "
            "absent from the baseline top-k."
        )
    st.caption(DATA_ATTRIBUTION)
    for note in fixture_notes(data) + notes:
        st.caption(f"⚠️ {note}")

    render_scenario_comparison(data, settings, summary, legend_labels(fmap))
    render_tables(data, settings.scenario, payloads, summary, exports_dir)


if __name__ == "__main__":
    main()
