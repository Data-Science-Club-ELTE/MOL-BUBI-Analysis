"""Tests for the dashboard skeleton: data loading, error messages and a headless app run."""

import io
import json
import math
import shutil
from dataclasses import replace
from pathlib import Path

import folium
import geopandas as gpd
import h3
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString
from streamlit.testing.v1 import AppTest

from bubi.dashboard.app import (
    CORRIDOR_ARROW_SIZE_PX,
    CORRIDOR_WEIGHT,
    LANE_ARROW_COLOR,
    LANE_ARROW_SIZE_PX,
    LANE_COLOR,
    LANE_WEIGHT,
    NO_LANE_COLOR,
    POPULATION_MAX_OPACITY,
    ROUTE_COLORS,
    ROUTE_FIELDS,
    ROUTE_LEVELS,
    ROUTE_WEIGHTS,
    STATION_FULL_ZOOM,
    STATION_MIN_RADIUS,
    STATION_RADIUS,
    STATION_SMALL_ZOOM,
    DirectionArrows,
    LaneStatusLayer,
    MapLegend,
    RouteVolumeLayer,
    Settings,
    StationMarkerCap,
    build_map,
    compass_headings,
    corridors_export_csv,
    corridors_geojson,
    export_csv,
    lane_status_geojson,
    legend_html,
    legend_labels,
    map_bounds,
    offset_line,
    population_opacity,
    route_volume_layer,
    route_volume_per_edge,
    shift_right,
    station_candidates_export_csv,
    station_candidates_geojson,
    volume_levels,
    write_scenario_exports,
)
from bubi.dashboard.comparison import (
    ScenarioSummary,
    build_scenario_summary,
    corridors_absent_from_baseline,
    newly_served_population_cells,
)
from bubi.dashboard.data import (
    DATA_DIR_ENV,
    OPTIONAL_TABLES,
    REQUIRED_TABLES,
    TABLE_ISSUES,
    DashboardDataError,
    as_id_list,
    cell_center,
    fixture_notes,
    for_scenario,
    load_config,
    load_dashboard_data,
    proposed_stations,
    resolve_table_paths,
)

APP_PATH = Path(__file__).resolve().parents[1] / "src" / "bubi" / "dashboard" / "app.py"


@pytest.fixture
def fixture_copy(tmp_path: Path, fixtures_dir: Path) -> Path:
    """A throwaway copy of the fixtures that tests can break."""
    target = tmp_path / "fixtures"
    shutil.copytree(fixtures_dir, target)
    return target


# ---------------------------------------------------------------- loader


def test_loads_all_fixture_tables(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    assert data.source == "fixtures"
    assert set(data.tables) == set(REQUIRED_TABLES) | set(OPTIONAL_TABLES)
    assert data.warnings == []
    assert len(data.get("stations")) > 0


def test_missing_required_table_gives_clear_error(fixture_copy: Path):
    (fixture_copy / "sample_stations.parquet").unlink()
    with pytest.raises(DashboardDataError) as err:
        load_dashboard_data(fixture_copy)
    message = str(err.value)
    assert "`stations` table is missing" in message
    assert "make fixtures" in message


def test_missing_optional_table_only_warns(fixture_copy: Path):
    (fixture_copy / "sample_corridors.parquet").unlink()
    data = load_dashboard_data(fixture_copy)
    assert "corridors" not in data.tables
    assert any("`corridors`" in w for w in data.warnings)


def test_invalid_table_names_the_contract(fixture_copy: Path):
    bad = pd.DataFrame([{"station_id": "x", "name": "Out of Budapest", "lat": 10.0, "lon": 19.0}])
    bad.to_parquet(fixture_copy / "sample_stations.parquet", index=False)
    with pytest.raises(DashboardDataError, match="does not match its data contract"):
        load_dashboard_data(fixture_copy)


def test_each_table_falls_back_to_fixtures_on_its_own(
    monkeypatch, tmp_path: Path, fixtures_dir: Path
):
    monkeypatch.delenv(DATA_DIR_ENV, raising=False)
    processed = tmp_path / "processed"
    processed.mkdir()
    shutil.copy(fixtures_dir / "sample_stations.parquet", processed / "stations.parquet")

    paths = resolve_table_paths(processed_dir=processed, fixtures_dir=fixtures_dir)

    assert paths["stations"] == (processed / "stations.parquet", "processed")
    assert paths["edges"] == (fixtures_dir / "sample_edges.parquet", "fixtures")


def test_fixture_notes_name_every_test_table(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    data.sources["stations"] = "processed"
    notes = fixture_notes(data)
    assert data.source == "mixed"
    assert len(notes) == len(data.tables) - 1
    assert not any("`stations`" in note for note in notes)
    assert any("`edges`" in note and "sample_edges.parquet" in note for note in notes)


def test_proposed_stations_skip_unranked_candidates(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    candidates = data.tables["station_candidates"].copy()
    candidates["rank"] = candidates["rank"].astype("Int64")
    scenario = "population_only"
    scenario_rows = for_scenario(candidates, scenario)
    selected_count = int(scenario_rows["rank"].notna().sum())
    candidates.loc[scenario_rows.index[0], "rank"] = pd.NA
    data.tables["station_candidates"] = candidates

    proposed = proposed_stations(data, scenario)
    assert len(proposed) == selected_count - 1
    assert proposed["rank"].notna().all()


def test_corrupt_file_gives_clear_error(fixture_copy: Path):
    (fixture_copy / "sample_edges.parquet").write_bytes(b"not a parquet file")
    with pytest.raises(DashboardDataError, match="could not be read"):
        load_dashboard_data(fixture_copy)


# ---------------------------------------------------------------- helpers


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("n1-n3-0", ["n1-n3-0"]),
        ("n1-n3-0, n3-n4-0", ["n1-n3-0", "n3-n4-0"]),
        ('["a", "b"]', ["a", "b"]),
        (["a", "b"], ["a", "b"]),
        (None, []),
    ],
)
def test_as_id_list(value, expected):
    assert as_id_list(value) == expected


def test_cell_center_rejects_invalid_ids():
    assert cell_center("not-a-cell") is None
    lat, lon = cell_center("891e037aacfffff")  # Deák Ferenc tér, res 9
    assert 47.4 < lat < 47.6 and 19.0 < lon < 19.1


def test_for_scenario_handles_missing_table():
    assert for_scenario(None, "baseline").empty


def test_offset_line_separates_directions():
    forward = [(19.05, 47.49), (19.06, 47.50)]
    there = offset_line(forward)
    back = offset_line(list(reversed(forward)))
    assert there[0] != back[-1]  # the two directions no longer overlap


def test_route_volume_per_edge(sample_routes):
    volumes = route_volume_per_edge(sample_routes[sample_routes["scenario"] == "baseline"])
    assert volumes["n1-n3-0"] == pytest.approx(16.731460433616498)


# ---------------------------------------------------------------- week 2: baseline map

ALL_LAYERS = Settings(
    scenario="baseline",
    basemap="OpenStreetMap",
    show_stations=True,
    show_proposed=True,
    show_population=False,
    show_lanes=True,
    show_routes=False,
    show_corridors=True,
    top_n=10,
)


def two_way_street(lane_forward: bool, lane_back: bool) -> gpd.GeoDataFrame:
    """One east-west street near Deák tér, stored as two directed edges."""
    line = LineString([(19.050, 47.497), (19.060, 47.497)])
    return gpd.GeoDataFrame(
        {
            "edge_id": ["a-b-0", "b-a-0"],
            "osm_way_id": [1, 1],
            "length_m": [750.0, 750.0],
            "has_dedicated_lane": [lane_forward, lane_back],
        },
        geometry=[line, line.reverse()],
        crs="EPSG:4326",
    )


def layers_of(fmap: folium.Map, kind: type) -> list:
    return [child for child in fmap._children.values() if isinstance(child, kind)]


def arrows_of(fmap: folium.Map, name: str) -> list:
    """The direction-arrow layer with this layer name, if it is on the map."""
    return [
        child
        for child in fmap._children.values()
        if isinstance(child, DirectionArrows) and child.layer_name == name
    ]


def all_children(element) -> list:
    found = []
    for child in element._children.values():
        found.append(child)
        found.extend(all_children(child))
    return found


def lines_by_status(geojson_text: str) -> dict[str, list]:
    """Parse lane_status_geojson output into {"yes": list of line coordinate lists}."""
    geojson = json.loads(geojson_text)
    assert geojson["type"] == "FeatureCollection"
    return {f["properties"]["lane"]: f["geometry"]["coordinates"] for f in geojson["features"]}


def test_lane_geojson_keeps_only_lane_directions():
    lines = lines_by_status(lane_status_geojson(two_way_street(lane_forward=True, lane_back=False)))

    # One feature for lane directions, holding one line for the lane edge only.
    assert set(lines) == {"yes"}
    assert len(lines["yes"]) == 1


def test_lane_geojson_draws_each_direction_on_its_right_side():
    lines = lines_by_status(lane_status_geojson(two_way_street(True, True)))

    # a-b-0 runs east, so its right-hand side is south; b-a-0 runs west.
    lats = [part[0][1] for part in lines["yes"]]
    assert min(lats) < 47.497 < max(lats)
    gap_m = (max(lats) - min(lats)) * 111_320
    assert 7.0 < gap_m < 9.0  # 4 m each side, within the ~1 m rounding


def test_lane_geojson_rounds_coordinates_to_about_one_metre():
    lines = lines_by_status(lane_status_geojson(two_way_street(True, True)))
    for lon, lat in lines["yes"][0]:
        assert round(lon, 5) == lon and round(lat, 5) == lat


def test_lane_geojson_of_no_edges_is_empty():
    empty = two_way_street(True, True).iloc[0:0]
    assert json.loads(lane_status_geojson(empty)) == {"type": "FeatureCollection", "features": []}


def test_lane_geojson_of_no_lane_edges_is_empty():
    no_lanes = two_way_street(False, False)
    assert json.loads(lane_status_geojson(no_lanes)) == {
        "type": "FeatureCollection",
        "features": [],
    }


def test_shift_right_moves_a_line_to_the_right_of_travel():
    east = LineString([(0, 0), (10, 0), (20, 0)])
    north = LineString([(0, 0), (0, 10)])

    shifted_east, shifted_north = shift_right(np.array([east, north]), 4.0)

    assert list(shifted_east.coords) == [(0, -4), (10, -4), (20, -4)]
    assert list(shifted_north.coords) == [(4, 0), (4, 10)]


def test_shift_right_keeps_repeated_points_in_place_of_crashing():
    line = LineString([(0, 0), (0, 0), (10, 0)])
    (shifted,) = shift_right(np.array([line]), 2.0)
    assert list(shifted.coords) == [(0, -2), (0, -2), (10, -2)]


def test_edges_are_one_geojson_layer_not_one_line_per_edge(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    settings = replace(ALL_LAYERS, show_stations=False, show_proposed=False, show_corridors=False)

    fmap, _ = build_map(data, settings)

    lane_layers = layers_of(fmap, LaneStatusLayer)
    assert len(lane_layers) == 1
    lines = lines_by_status(lane_layers[0].geojson)
    lane_edges = int(data.get("edges")["has_dedicated_lane"].sum())
    assert sum(len(parts) for parts in lines.values()) == lane_edges
    assert "no" not in lines
    assert not any(isinstance(c, folium.PolyLine) for c in all_children(fmap))
    assert "L.geoJson(" in fmap.get_root().render()


def test_corridor_layer_reports_unknown_edges(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    corridors = data.get("corridors").copy()
    first_baseline = corridors.index[corridors["scenario"] == "baseline"][0]
    corridors.loc[first_baseline, "edge_ids"] = '["missing-edge"]'
    data.tables["corridors"] = corridors

    _, notes = build_map(data, replace(ALL_LAYERS, scenario="baseline"))

    assert any("missing-edge" in note for note in notes)


def test_stations_are_one_geojson_layer(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    settings = replace(ALL_LAYERS, show_lanes=False, show_proposed=False, show_corridors=False)

    fmap, _ = build_map(data, settings)

    station_layers = layers_of(fmap, folium.GeoJson)
    assert len(station_layers) == 1
    assert len(station_layers[0].data["features"]) == len(data.get("stations"))
    assert not any(isinstance(c, folium.CircleMarker) for c in all_children(fmap))


def test_station_markers_shrink_with_zoom(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), ALL_LAYERS)

    caps = layers_of(fmap, StationMarkerCap)
    station_layer = layers_of(fmap, folium.GeoJson)[0]
    assert len(caps) == 1
    assert caps[0].source == station_layer.get_name()
    assert (caps[0].radius, caps[0].min_radius) == (STATION_RADIUS, STATION_MIN_RADIUS)
    assert (caps[0].small_zoom, caps[0].full_zoom) == (STATION_SMALL_ZOOM, STATION_FULL_ZOOM)
    assert caps[0].step > 0
    # Added after the markers it resizes.
    children = list(fmap._children.values())
    assert children.index(station_layer) < children.index(caps[0])
    html = fmap.get_root().render()
    for token in ("setRadius", "setStyle", "zoomend"):
        assert token in html


def test_station_marker_cap_follows_the_station_toggle(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), replace(ALL_LAYERS, show_stations=False))

    assert layers_of(fmap, StationMarkerCap) == []
    assert "setRadius" not in fmap.get_root().render()


def test_proposed_station_markers_keep_their_size(fixtures_dir: Path):
    fmap, _ = build_map(
        load_dashboard_data(fixtures_dir), replace(ALL_LAYERS, scenario="lane_aware")
    )

    proposed = next(
        child
        for child in fmap._children.values()
        if getattr(child, "layer_name", None) == "Proposed stations"
    )
    markers = [
        child for child in proposed._children.values() if isinstance(child, folium.CircleMarker)
    ]
    assert markers
    assert all(marker.options["radius"] == 8 for marker in markers)
    assert layers_of(fmap, StationMarkerCap)[0].source != proposed.get_name()


def test_lane_colours_are_chosen_in_the_browser(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), ALL_LAYERS)
    html = fmap.get_root().render()

    # No per-edge style table in the page: one JS function picks the colour.
    assert "_styler" not in html
    assert LANE_COLOR in html and NO_LANE_COLOR in html
    assert "preferCanvas" in html


# ---------------------------------------------------------------- direction arrows


def test_lane_arrows_reference_the_lane_layer(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), ALL_LAYERS)

    arrows = arrows_of(fmap, "Bike-lane direction arrows")
    lane_layers = layers_of(fmap, LaneStatusLayer)
    assert len(arrows) == 1 and len(lane_layers) == 1
    assert arrows[0].source == lane_layers[0].get_name()
    # The lane layer must be added first: the arrows read its geometry on the page.
    children = list(fmap._children.values())
    assert children.index(lane_layers[0]) < children.index(arrows[0])
    assert lane_layers[0].get_name() in fmap.get_root().render()


def test_lane_arrows_are_drawn_in_screen_space(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), ALL_LAYERS)
    arrows = arrows_of(fmap, "Bike-lane direction arrows")[0]

    assert arrows.size == LANE_ARROW_SIZE_PX
    # As wide as the lane stroke, so the arrowhead stays inside the lane line.
    assert arrows.width == LANE_WEIGHT
    html = fmap.get_root().render()
    for token in (
        "getLatLngs()",
        "eachLayer",
        "setLatLngs",
        "L.polygon(",
        "fillColor",
        "total / 2",
        "deg * kx",
        "zoomend",
    ):
        assert token in html
    # Screen-space glyphs need a rebuild on zoom only: panning must not redraw them.
    assert "moveend" not in html
    # Same renderer as the lanes, so later layers (stations) paint above the arrows.
    assert "L.svg(" not in html
    # No second copy of the network: the layer never receives coordinates of its own.
    assert not hasattr(arrows, "data")


def test_lane_arrows_follow_the_lane_toggle(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    shown, _ = build_map(data, ALL_LAYERS)
    hidden, _ = build_map(data, replace(ALL_LAYERS, show_lanes=False, show_corridors=False))

    assert arrows_of(shown, "Bike-lane direction arrows")
    assert not arrows_of(hidden, "Bike-lane direction arrows")
    assert "L.polygon(" in shown.get_root().render()
    assert "L.polygon(" not in hidden.get_root().render()


def test_lane_arrows_tolerate_an_empty_lane_layer(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    data.tables["edges"] = two_way_street(lane_forward=False, lane_back=False)

    fmap, _ = build_map(data, replace(ALL_LAYERS, show_corridors=False))

    assert len(arrows_of(fmap, "Bike-lane direction arrows")) == 1
    assert "getLayers()[0]" in fmap.get_root().render()


def test_corridor_arrows_reference_the_corridor_layer(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), ALL_LAYERS)

    arrows = arrows_of(fmap, "Corridor direction arrows")
    assert len(arrows) == 1 and arrows[0].group
    group = fmap._children[arrows[0].source]
    assert isinstance(group, folium.FeatureGroup)
    children = list(fmap._children.values())
    station_layer = layers_of(fmap, folium.GeoJson)[0]
    # Drawn over the corridor lines, under the stations added later.
    assert children.index(group) < children.index(arrows[0]) < children.index(station_layer)


def test_corridor_arrows_use_the_corridor_stroke_width(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), ALL_LAYERS)
    arrows = arrows_of(fmap, "Corridor direction arrows")[0]

    assert arrows.width == CORRIDOR_WEIGHT
    assert arrows.size == CORRIDOR_ARROW_SIZE_PX


def test_corridor_arrows_are_absent_without_corridors(fixtures_dir: Path):
    fmap, _ = build_map(
        load_dashboard_data(fixtures_dir), replace(ALL_LAYERS, show_corridors=False)
    )

    assert arrows_of(fmap, "Corridor direction arrows") == []


def test_legend_records_its_rows(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), ALL_LAYERS)

    legend = layers_of(fmap, MapLegend)[0]
    assert "Bike lane in this direction" in legend.labels
    assert "Existing station" in legend.labels
    assert legend_labels(fmap) == set(legend.labels)


def test_skip_legend_drops_only_the_named_rows(fixtures_dir: Path):
    fmap, _ = build_map(
        load_dashboard_data(fixtures_dir),
        ALL_LAYERS,
        skip_legend={"Bike lane in this direction", "Existing station"},
    )

    labels = layers_of(fmap, MapLegend)[0].labels
    assert "Bike lane in this direction" not in labels
    assert "Existing station" not in labels
    assert "Priority corridor (missing lane)" in labels


def _comparison_settings(settings: Settings, scenario: str) -> Settings:
    """The main settings minus the three layers the small maps leave out."""
    return replace(
        settings,
        scenario=scenario,
        show_lanes=False,
        show_routes=False,
        show_population=False,
    )


def test_comparison_legend_disappears_when_the_main_legend_covers_it(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    main, _ = build_map(data, replace(ALL_LAYERS, scenario="lane_aware"))

    small, _ = build_map(
        data, _comparison_settings(ALL_LAYERS, "lane_aware"), skip_legend=legend_labels(main)
    )

    assert layers_of(small, MapLegend) == []


def test_comparison_legend_keeps_rows_the_main_legend_does_not_have(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    main, _ = build_map(data, replace(ALL_LAYERS, scenario="lane_aware"))

    small, _ = build_map(
        data,
        _comparison_settings(ALL_LAYERS, "lane_aware"),
        summary=build_scenario_summary(data),
        robustness_style=True,
        skip_legend=legend_labels(main),
    )

    assert layers_of(small, MapLegend)[0].labels == ["Robust corridor (top-k in all 3)"]


def test_legend_explains_the_arrows(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    shown, _ = build_map(data, ALL_LAYERS)
    hidden, _ = build_map(data, replace(ALL_LAYERS, show_lanes=False))

    shown_legend = layers_of(shown, MapLegend)[0].html
    assert "Bike lane in this direction" in shown_legend
    assert LANE_ARROW_COLOR in shown_legend
    assert shown_legend.count("Bike lane in this direction") == 1
    assert "Arrow points" not in shown_legend
    assert "Arrow" not in layers_of(hidden, MapLegend)[0].html


def test_legend_explains_the_lane_colours(fixtures_dir: Path):
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), ALL_LAYERS)

    legends = layers_of(fmap, MapLegend)
    assert len(legends) == 1
    html = legends[0].html
    assert "Bike lane in this direction" in html and LANE_COLOR in html
    assert "No bike lane in this direction" not in html
    assert "right-hand side of travel" in html
    assert "Existing station" in html


def test_legend_lists_only_layers_that_are_shown(fixtures_dir: Path):
    settings = replace(ALL_LAYERS, show_lanes=False, show_proposed=False, show_corridors=False)
    fmap, _ = build_map(load_dashboard_data(fixtures_dir), settings)

    html = layers_of(fmap, MapLegend)[0].html
    assert "Existing station" in html
    assert "bike lane" not in html.lower()


def test_legend_html_escapes_labels():
    assert "&lt;b&gt;" in legend_html([("", "<b>")])


@pytest.mark.parametrize(
    ("toggle", "layer_name"),
    [("show_lanes", "Bike-lane status"), ("show_stations", "Existing stations")],
)
def test_layer_toggles_remove_the_layer(fixtures_dir: Path, toggle: str, layer_name: str):
    data = load_dashboard_data(fixtures_dir)

    shown, _ = build_map(data, ALL_LAYERS)
    hidden, _ = build_map(data, replace(ALL_LAYERS, **{toggle: False}))

    def names(fmap):
        return {getattr(c, "layer_name", None) for c in fmap._children.values()}

    assert layer_name in names(shown)
    assert layer_name not in names(hidden)


def test_proposed_stations_sit_on_the_h3_cell_centre(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    fmap, _ = build_map(data, replace(ALL_LAYERS, scenario="lane_aware"))

    layer = next(
        child
        for child in fmap._children.values()
        if getattr(child, "layer_name", None) == "Proposed stations"
    )
    markers = [
        child for child in layer._children.values() if isinstance(child, folium.CircleMarker)
    ]
    expected = {
        h3.cell_to_latlng(cell) for cell in proposed_stations(data, "lane_aware")["cell_id"]
    }
    assert markers
    for marker in markers:
        lat, lon = marker.location
        assert any(
            math.isclose(lat, e_lat) and math.isclose(lon, e_lon) for e_lat, e_lon in expected
        )
    assert not any(isinstance(c, folium.RegularPolygonMarker) for c in all_children(fmap))
    assert "leaflet-dvf" not in fmap.get_root().render()


def test_map_opens_on_every_station_and_edge(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    stations, edges = data.get("stations"), data.get("edges")

    (south, west), (north, east) = map_bounds(stations, edges)

    min_lon, min_lat, max_lon, max_lat = edges.total_bounds
    assert south <= min(stations["lat"].min(), min_lat)
    assert north >= max(stations["lat"].max(), max_lat)
    assert west <= min(stations["lon"].min(), min_lon)
    assert east >= max(stations["lon"].max(), max_lon)
    fmap, _ = build_map(data, ALL_LAYERS)
    assert "fitBounds" in fmap.get_root().render()


def test_map_bounds_without_data_is_none():
    assert map_bounds(None, None) is None


def test_population_opacity_runs_from_nothing_to_the_maximum():
    assert population_opacity(0.0, 5_000.0) == 0.0
    assert population_opacity(2_500.0, 5_000.0) == pytest.approx(0.45)
    assert population_opacity(5_000.0, 5_000.0) == pytest.approx(POPULATION_MAX_OPACITY)
    assert population_opacity(9_000.0, 5_000.0) == pytest.approx(POPULATION_MAX_OPACITY)
    assert population_opacity(10.0, 0.0) == 0.0


# ---------------------------------------------------------------- app


def _run_app(monkeypatch, data_dir: Path | None = None) -> AppTest:
    if data_dir is not None:
        monkeypatch.setenv(DATA_DIR_ENV, str(data_dir))
    return AppTest.from_file(str(APP_PATH), default_timeout=60).run()


def test_app_runs_on_fixtures(monkeypatch, fixtures_dir: Path):
    at = _run_app(monkeypatch, fixtures_dir)
    assert not at.exception
    assert not at.error
    assert len(at.metric) == 4
    assert any("is read from test data" in c.value for c in at.caption)


def test_app_shows_bkk_and_osm_attribution(monkeypatch, fixtures_dir: Path):
    at = _run_app(monkeypatch, fixtures_dir)
    captions = [c.value for c in at.caption]
    assert any("Data source: BKK Zrt." in c and "OpenStreetMap" in c for c in captions)


def test_app_reports_map_preparation_time(monkeypatch, fixtures_dir: Path):
    at = _run_app(monkeypatch, fixtures_dir)
    assert any("directed street edges" in c.value for c in at.caption)


@pytest.mark.parametrize("label", ["Bike-lane coverage", "Existing stations"])
def test_app_layer_toggles_run(monkeypatch, fixtures_dir: Path, label: str):
    at = _run_app(monkeypatch, fixtures_dir)
    toggle = next(box for box in at.sidebar.checkbox if box.label == label)
    toggle.uncheck().run()
    assert not at.exception
    assert not at.error


def test_app_runs_with_light_basemap(monkeypatch, fixtures_dir: Path):
    at = _run_app(monkeypatch, fixtures_dir)
    at.sidebar.selectbox[0].set_value("Light grey (Esri)").run()
    assert not at.exception


@pytest.mark.parametrize("scenario", ["lane_aware", "population_only"])
def test_app_switches_scenario(monkeypatch, fixtures_dir: Path, scenario: str):
    at = _run_app(monkeypatch, fixtures_dir)
    at.sidebar.radio[0].set_value(scenario).run()
    assert not at.exception


def test_app_shows_error_instead_of_crashing(monkeypatch, fixture_copy: Path):
    (fixture_copy / "sample_edges.parquet").unlink()
    at = _run_app(monkeypatch, fixture_copy)
    assert not at.exception
    assert at.error and "`edges` table is missing" in at.error[0].value


# ---------------------------------------------------------------- week 3: route volume


def street_routes(forward_trips: float, back_trips: float, **extra) -> pd.DataFrame:
    """Baseline routes along the two directions of two_way_street()."""
    return pd.DataFrame(
        {
            "scenario": ["baseline", "baseline"],
            "start_station_id": ["s1", "s2"],
            "end_station_id": ["s2", "s1"],
            "route_type": ["synthetic", "synthetic"],
            "edges": [["a-b-0"], ["b-a-0"]],
            "trip_count": [forward_trips, back_trips],
            **extra,
        }
    )


def features_by_edge(layer) -> dict[str, dict]:
    """route_volume_layer's column arrays, regrouped into one dict per edge."""
    data = json.loads(layer.data)
    rows = zip(*(data[field] for field in ROUTE_FIELDS))
    return {row[0]: dict(zip(ROUTE_FIELDS, row)) for row in rows}


def test_route_volume_counts_a_repeated_edge_once():
    routes = street_routes(10, 5).assign(edges=[["a-b-0", "a-b-0"], ["b-a-0"]])
    assert route_volume_per_edge(routes)["a-b-0"] == 10.0


def test_volume_levels_run_from_lightest_to_darkest_with_volume():
    levels = volume_levels(np.array([1.0, 2.0, 3.0, 4.0, 100.0]))
    assert levels[0] == 0
    assert levels[-1] == ROUTE_LEVELS - 1
    assert levels.tolist() == sorted(levels.tolist())


def test_volume_levels_put_equal_volumes_on_one_level():
    levels = volume_levels(np.array([7.0, 7.0, 7.0]))
    assert levels.tolist() == [ROUTE_LEVELS - 1] * 3


def test_volume_levels_rank_volumes_so_one_outlier_does_not_flatten_the_scale():
    # A linear scale would leave all five small edges at level 0.
    levels = volume_levels(np.array([1.0, 2.0, 3.0, 4.0, 5.0, 1_000_000.0]))
    assert levels[4] > ROUTE_LEVELS // 4
    assert levels[-1] == ROUTE_LEVELS - 1


def test_route_gradient_runs_from_the_lightest_to_the_darkest_purple():
    assert ROUTE_COLORS[0] == "#9775fa"
    assert ROUTE_COLORS[-1] == "#4527a0"
    assert len(set(ROUTE_COLORS)) == ROUTE_LEVELS


def test_route_layer_has_one_feature_per_used_direction():
    layer = route_volume_layer(two_way_street(False, False), street_routes(300, 20))
    features = features_by_edge(layer)
    assert set(features) == {"a-b-0", "b-a-0"}
    assert features["a-b-0"]["volume"] == 300
    assert features["b-a-0"]["volume"] == 20
    assert layer.n_edges == 2


def test_route_layer_colour_and_width_grow_with_volume():
    features = features_by_edge(
        route_volume_layer(two_way_street(False, False), street_routes(300, 20))
    )
    busy, quiet = features["a-b-0"]["step"], features["b-a-0"]["step"]
    assert busy > quiet  # later steps are darker in ROUTE_COLORS and wider in ROUTE_WEIGHTS
    assert ROUTE_WEIGHTS[busy] > ROUTE_WEIGHTS[quiet]


def test_route_layer_draws_each_direction_on_its_right_side():
    features = features_by_edge(
        route_volume_layer(two_way_street(False, False), street_routes(300, 20))
    )
    street_lat = 47.497
    # east-bound a->b sits south of the street, west-bound b->a north of it
    assert all(lat < street_lat for lat in features["a-b-0"]["coords"][1::2])
    assert all(lat > street_lat for lat in features["b-a-0"]["coords"][1::2])


def test_route_tooltip_fields_give_direction_and_lane_status():
    features = features_by_edge(
        route_volume_layer(two_way_street(True, False), street_routes(300, 20))
    )
    forward, back = features["a-b-0"], features["b-a-0"]
    assert (forward["heading"], back["heading"]) == ("E", "W")
    assert (forward["lane"], back["lane"]) == (1, 0)


def test_compass_headings():
    lines = np.array(
        [
            LineString([(0, 0), (0, 10)]),
            LineString([(0, 0), (10, 10)]),
            LineString([(0, 0), (0, -10)]),
            LineString([(0, 0), (-10, 0)]),
        ]
    )
    assert compass_headings(lines).tolist() == ["N", "NE", "S", "W"]


def test_route_layer_is_labelled_synthetic():
    layer = route_volume_layer(two_way_street(False, False), street_routes(300, 20))
    assert "Synthetic" in layer.label and "D5" in layer.label


def test_route_layer_labels_observed_routes_honestly():
    routes = street_routes(300, 20).assign(route_type=["observed", "synthetic"])
    layer = route_volume_layer(two_way_street(False, False), routes)
    assert layer.label == "Synthetic + observed routes"


def test_route_layer_notes_edges_missing_from_the_network():
    routes = street_routes(300, 20).assign(edges=[["a-b-0"], ["x-y-0"]])
    layer = route_volume_layer(two_way_street(False, False), routes)
    assert set(features_by_edge(layer)) == {"a-b-0"}
    assert any("1 edge(s)" in note for note in layer.notes)


def test_route_layer_turns_bad_routes_into_a_note():
    layer = route_volume_layer(two_way_street(False, False), street_routes(-5, 20))
    assert layer.legend == []
    assert any("could not be computed" in note for note in layer.notes)


def test_route_layer_on_the_map_shows_label_tooltip_and_legend(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    fmap, _ = build_map(data, replace(ALL_LAYERS, show_routes=True))
    assert len(layers_of(fmap, RouteVolumeLayer)) == 1
    html = fmap.get_root().render()
    assert "bindTooltip" in html
    assert "Synthetic demo data (D5)" in html
    for field in ("Edge ", "Direction: ", "Trips: ", "Bike lane in this direction: "):
        assert field in html
    assert "trips" in layers_of(fmap, MapLegend)[0].html


def test_route_toggle_removes_the_layer(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    fmap, _ = build_map(data, replace(ALL_LAYERS, show_routes=False))
    assert layers_of(fmap, RouteVolumeLayer) == []


def test_app_route_layer_toggle_runs(monkeypatch, fixtures_dir: Path):
    at = _run_app(monkeypatch, fixtures_dir)
    toggle = next(box for box in at.sidebar.checkbox if box.label == "Synthetic routes")
    toggle.check().run()
    assert not at.exception
    assert not at.error
    toggle.uncheck().run()
    assert not at.exception


@pytest.mark.parametrize(
    "edge_ids",
    [np.array(["a-b-0", "b-c-0"]), ["a-b-0", "b-c-0"], '["a-b-0", "b-c-0"]', "a-b-0,b-c-0"],
)
def test_export_csv_writes_edge_ids_as_a_json_array(edge_ids):
    table = pd.DataFrame({"corridor_id": ["c1"], "edge_ids": [edge_ids], "rank": [1]})
    exported = pd.read_csv(io.BytesIO(export_csv(table)))
    assert json.loads(exported.loc[0, "edge_ids"]) == ["a-b-0", "b-c-0"]


def test_export_csv_keeps_tables_without_edge_ids():
    table = pd.DataFrame({"cell_id": ["891e037aacfffff"], "rank": [1]})
    assert export_csv(table) == table.to_csv(index=False).encode("utf-8")


def test_missing_config_falls_back_to_defaults(tmp_path: Path):
    assert load_config(tmp_path / "missing.yaml") == {}


@pytest.mark.parametrize("text", ["scenarios: [unclosed", "- just\n- a list\n"])
def test_broken_config_is_reported_not_ignored(tmp_path: Path, text: str):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(DashboardDataError, match="Using default settings"):
        load_config(path)


# ---------------------------------------------------------------- week 4: exports & blocked states


@pytest.mark.parametrize(
    ("table_name", "filename"),
    [
        ("corridors", "sample_corridors.parquet"),
        ("station_candidates", "sample_station_candidates.parquet"),
        ("edge_scores", "sample_edge_scores.parquet"),
        ("population", "sample_population.parquet"),
        ("routes", "sample_routes.parquet"),
    ],
)
def test_missing_table_names_file_and_producing_issue(
    fixture_copy: Path, table_name: str, filename: str
):
    (fixture_copy / filename).unlink()
    data = load_dashboard_data(fixture_copy)

    assert table_name in data.table_errors
    error_text = data.table_errors[table_name]
    assert filename in error_text
    assert f"{table_name}.parquet" in error_text
    assert TABLE_ISSUES[table_name] in error_text
    assert any(TABLE_ISSUES[table_name] in w and filename in w for w in data.warnings)


def test_invalid_corridors_names_file_and_issue(fixture_copy: Path):
    bad = pd.DataFrame([{"scenario": "baseline", "corridor_id": "c1", "rank": -5}])
    bad.to_parquet(fixture_copy / "sample_corridors.parquet", index=False)

    data = load_dashboard_data(fixture_copy)

    assert "corridors" in data.table_errors
    assert "sample_corridors.parquet" in data.table_errors["corridors"]
    assert TABLE_ISSUES["corridors"] in data.table_errors["corridors"]


def test_build_map_reports_blocked_layers_instead_of_silent_empty_layer(fixture_copy: Path):
    for filename in (
        "sample_corridors.parquet",
        "sample_station_candidates.parquet",
        "sample_population.parquet",
        "sample_routes.parquet",
    ):
        (fixture_copy / filename).unlink()

    data = load_dashboard_data(fixture_copy)
    settings = replace(
        ALL_LAYERS,
        scenario="lane_aware",
        show_population=True,
        show_routes=True,
        show_corridors=True,
        show_proposed=True,
    )
    _, notes = build_map(data, settings)

    joined = "\n".join(notes)
    for table_name in ("corridors", "station_candidates", "population", "routes"):
        assert f"{table_name}.parquet" in joined
        assert TABLE_ISSUES[table_name] in joined


def test_app_shows_blocked_warning_when_corridors_missing(monkeypatch, fixture_copy: Path):
    (fixture_copy / "sample_corridors.parquet").unlink()
    at = _run_app(monkeypatch, fixture_copy)

    assert not at.exception
    warnings = [w.value for w in at.warning]
    assert any("sample_corridors.parquet" in w and TABLE_ISSUES["corridors"] in w for w in warnings)


def test_corridors_exports_open_as_plain_csv_and_geojson_with_demo_labels(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    corridors = data.get("corridors")
    edges = data.get("edges")

    csv_bytes = corridors_export_csv(
        corridors,
        "baseline",
        demo_notice="Synthetic demo data (D5) · sample fixtures",
        synthetic_label="Synthetic demo data (D5): not observed cycling",
    )
    csv_df = pd.read_csv(io.BytesIO(csv_bytes))
    assert not csv_df.empty
    assert (csv_df["scenario"] == "baseline").all()
    assert (csv_df["demo_notice"] == "Synthetic demo data (D5) · sample fixtures").all()
    assert (csv_df["synthetic_label"] == "Synthetic demo data (D5): not observed cycling").all()
    assert isinstance(json.loads(csv_df.loc[0, "edge_ids"]), list)

    gj_bytes = corridors_geojson(
        corridors,
        edges,
        "baseline",
        demo_notice="Synthetic demo data (D5) · sample fixtures",
        synthetic_label="Synthetic demo data (D5): not observed cycling",
    )
    parsed = json.loads(gj_bytes.decode("utf-8"))
    assert parsed["type"] == "FeatureCollection"
    assert "D5" in parsed["metadata"]["demo_notice"]
    assert "Synthetic" in parsed["metadata"]["synthetic_label"]
    assert len(parsed["features"]) == len(csv_df)
    for feature in parsed["features"]:
        assert feature["geometry"]["type"] in ("LineString", "MultiLineString")
        assert feature["properties"]["demo_notice"] == "Synthetic demo data (D5) · sample fixtures"
        assert "Synthetic" in feature["properties"]["synthetic_label"]

    gdf = gpd.read_file(io.BytesIO(gj_bytes))
    assert len(gdf) == len(csv_df)
    assert "demo_notice" in gdf.columns and "synthetic_label" in gdf.columns


def test_station_candidates_exports_open_as_plain_csv_and_geojson(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    candidates = data.get("station_candidates").copy()
    candidates["rank"] = candidates["rank"].astype("Int64")
    candidates.loc[candidates.index[1], "rank"] = pd.NA

    csv_bytes = station_candidates_export_csv(
        candidates,
        "lane_aware",
        demo_notice="Synthetic demo data (D5) · sample fixtures",
        synthetic_label="Synthetic demo data (D5): not observed cycling",
    )
    csv_df = pd.read_csv(io.BytesIO(csv_bytes))
    assert len(csv_df) == 3
    assert (csv_df["demo_notice"] == "Synthetic demo data (D5) · sample fixtures").all()
    assert "Synthetic" in csv_df.loc[0, "synthetic_label"]

    gj_bytes = station_candidates_geojson(
        candidates,
        "lane_aware",
        demo_notice="Synthetic demo data (D5) · sample fixtures",
        synthetic_label="Synthetic demo data (D5): not observed cycling",
    )
    parsed = json.loads(gj_bytes.decode("utf-8"))
    assert parsed["type"] == "FeatureCollection"
    assert len(parsed["features"]) == 3
    ranks = [f["properties"]["rank"] for f in parsed["features"]]
    assert 1 in ranks and None in ranks
    for feature in parsed["features"]:
        assert feature["geometry"]["type"] == "Point"
        assert feature["properties"]["demo_notice"] == "Synthetic demo data (D5) · sample fixtures"
        assert "Synthetic" in feature["properties"]["synthetic_label"]

    gdf = gpd.read_file(io.BytesIO(gj_bytes))
    assert len(gdf) == 3


def test_export_builders_enforce_contract_schemas(sample_edges):
    bad_corridors = pd.DataFrame([{"scenario": "baseline", "corridor_id": "c1"}])
    with pytest.raises(Exception):
        corridors_export_csv(bad_corridors, "baseline")
    with pytest.raises(Exception):
        corridors_geojson(bad_corridors, sample_edges, "baseline")

    bad_candidates = pd.DataFrame([{"scenario": "baseline", "cell_id": "891e037aacfffff"}])
    with pytest.raises(Exception):
        station_candidates_export_csv(bad_candidates, "lane_aware")
    with pytest.raises(Exception):
        station_candidates_geojson(bad_candidates, "lane_aware")


def test_write_scenario_exports_writes_files_with_scenario_in_name(
    tmp_path: Path, fixtures_dir: Path
):
    data = load_dashboard_data(fixtures_dir)
    written, notes = write_scenario_exports(data, "lane_aware", exports_dir=tmp_path)

    names = sorted(p.name for p in written)
    assert names == [
        "corridors_lane_aware.csv",
        "corridors_lane_aware.geojson",
        "station_candidates_lane_aware.csv",
        "station_candidates_lane_aware.geojson",
    ]
    assert notes == []
    for path in written:
        assert path.exists() and path.stat().st_size > 0
        if path.suffix == ".csv":
            df = pd.read_csv(path)
            assert "demo_notice" in df.columns and "synthetic_label" in df.columns
        else:
            gdf = gpd.read_file(path)
            assert "demo_notice" in gdf.columns and "synthetic_label" in gdf.columns


def test_app_exposes_csv_and_geojson_exports_and_saves_to_exports_dir(
    monkeypatch, tmp_path: Path, fixtures_dir: Path
):
    config_path = tmp_path / "config.yaml"
    exports_dir = tmp_path / "outputs" / "exports"
    config_path.write_text(
        f"paths:\n  exports_dir: '{exports_dir}'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("bubi.dashboard.data.CONFIG_PATH", config_path)

    at = _run_app(monkeypatch, fixtures_dir)
    at.sidebar.radio[0].set_value("lane_aware").run()
    assert not at.exception

    save_btn = next(b for b in at.sidebar.button if "Save exports" in b.label)
    save_btn.click().run()
    assert not at.exception
    assert (exports_dir / "corridors_lane_aware.csv").exists()
    assert (exports_dir / "corridors_lane_aware.geojson").exists()
    assert (exports_dir / "station_candidates_lane_aware.csv").exists()
    assert (exports_dir / "station_candidates_lane_aware.geojson").exists()


def test_app_starts_cleanly_from_processed_tables(monkeypatch):
    monkeypatch.delenv(DATA_DIR_ENV, raising=False)
    at = _run_app(monkeypatch, None)
    assert not at.exception
    assert not at.error


# ---------------------------------------------------------------- week 5: scenario difference


def test_newly_served_cells_exclude_existing_catchment():
    cell = h3.latlng_to_cell(47.4979, 19.0402, 9)
    far_cell = h3.latlng_to_cell(47.5500, 19.1500, 9)
    population = pd.DataFrame({"cell_id": [cell, far_cell], "population": [120.0, 80.0]})
    proposed = pd.DataFrame({"cell_id": [cell]})
    existing_far = pd.DataFrame({"station_id": ["s1"], "lat": [47.6], "lon": [19.2]})

    served = newly_served_population_cells(population, existing_far, proposed)

    assert served["cell_id"].tolist() == [cell]
    assert served["population"].sum() == 120.0


def test_newly_served_cells_are_empty_when_an_existing_station_covers_them():
    cell = h3.latlng_to_cell(47.4979, 19.0402, 9)
    population = pd.DataFrame({"cell_id": [cell], "population": [120.0]})
    proposed = pd.DataFrame({"cell_id": [cell]})
    existing = pd.DataFrame({"station_id": ["s1"], "lat": [47.4979], "lon": [19.0402]})

    assert newly_served_population_cells(population, existing, proposed).empty


def test_corridors_absent_from_baseline_compare_by_edge_not_corridor_id():
    corridors = pd.DataFrame(
        {
            "scenario": ["baseline", "baseline", "lane_aware", "lane_aware"],
            "corridor_id": ["corr_bl_01", "corr_bl_02", "corr_la_01", "corr_la_02"],
            "edge_ids": [["a-b-0"], ["b-c-0"], ["a-b-0"], ["c-d-0"]],
            "score": [10.0, 5.0, 10.0, 5.0],
            "rank": [1, 2, 1, 2],
        }
    )

    new = corridors_absent_from_baseline(corridors, "lane_aware")

    assert new["corridor_id"].tolist() == ["corr_la_02"]
    assert new["edge_ids"].tolist() == [["c-d-0"]]
    assert corridors_absent_from_baseline(corridors, "baseline").empty


def test_scenario_summary_reports_absolute_and_per_person_numbers(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    summary = build_scenario_summary(data)

    metrics = summary.metrics.set_index("scenario")
    assert metrics.loc["baseline", "newly served people (M1)"] == 0
    assert pd.isna(metrics.loc["baseline", "demand per newly served person (M11)"])
    assert metrics.loc["lane_aware", "newly served people (M1)"] > 0
    assert metrics.loc["population_only", "newly served people (M1)"] > 0
    assert pd.notna(metrics.loc["lane_aware", "demand per newly served person (M11)"])
    assert set(summary.corridor_labels.values()) == {"robust"}


def _summary_with_new_corridor(scenario: str, corridor) -> ScenarioSummary:
    summary = ScenarioSummary(top_k=10, walk_coverage_m=350.0)
    summary.new_corridors = {
        name: pd.DataFrame() for name in ("baseline", "lane_aware", "population_only")
    }
    summary.new_corridors[scenario] = corridor
    summary.corridor_labels[(scenario, str(corridor.iloc[0]["corridor_id"]))] = "station_dependent"
    return summary


def test_difference_layer_draws_only_the_active_scenarios_new_corridors(fixtures_dir: Path):
    data = load_dashboard_data(fixtures_dir)
    corridors = data.get("corridors")
    lane_aware = for_scenario(corridors, "lane_aware").head(1)
    population_only = (
        for_scenario(corridors, "population_only").head(1).assign(corridor_id="only_population")
    )

    settings = replace(ALL_LAYERS, scenario="lane_aware", show_diff=True)
    fmap, notes = build_map(
        data, settings, summary=_summary_with_new_corridor("lane_aware", lane_aware)
    )

    layer = next(
        child
        for child in fmap._children.values()
        if getattr(child, "layer_name", None) == "New corridors vs baseline (1)"
    )
    assert any(isinstance(child, folium.PolyLine) for child in layer._children.values())
    assert "station_dependent" in fmap.get_root().render()
    assert notes == []

    other_map, _ = build_map(
        data,
        replace(settings, scenario="population_only"),
        summary=_summary_with_new_corridor("population_only", population_only),
    )
    other_names = {getattr(child, "layer_name", None) for child in other_map._children.values()}
    assert "New corridors vs baseline (1)" in other_names
    other_layer = next(
        child
        for child in other_map._children.values()
        if getattr(child, "layer_name", None) == "New corridors vs baseline (1)"
    )
    assert any(isinstance(child, folium.PolyLine) for child in other_layer._children.values())
    assert "only_population" in other_map.get_root().render()


def test_difference_toggle_is_enabled_off_baseline_and_runs(monkeypatch, fixtures_dir: Path):
    at = _run_app(monkeypatch, fixtures_dir)
    baseline_toggle = next(
        box for box in at.sidebar.checkbox if box.label == "Show difference vs baseline"
    )
    assert baseline_toggle.disabled

    at.sidebar.radio[0].set_value("lane_aware").run()
    toggle = next(box for box in at.sidebar.checkbox if box.label == "Show difference vs baseline")
    assert not toggle.disabled
    toggle.check().run()

    assert not at.exception
    captions = [c.value for c in at.caption]
    assert any("Difference vs baseline:" in caption for caption in captions)
    assert any("Scenario map load time" in caption for caption in captions)


def test_demo_notice_names_fixture_scale(monkeypatch, fixtures_dir: Path):
    at = _run_app(monkeypatch, fixtures_dir)

    assert any("fixture-scale sample data" in w.value for w in at.warning)
    assert any("fixture-scale" in c.value for c in at.caption)


def test_corridor_table_shows_a_robustness_label(monkeypatch, fixtures_dir: Path):
    at = _run_app(monkeypatch, fixtures_dir)

    corridor_tables = [
        frame.value for frame in at.dataframe if "robustness" in getattr(frame.value, "columns", [])
    ]
    assert corridor_tables
    assert set(corridor_tables[0]["robustness"]) == {"robust"}
