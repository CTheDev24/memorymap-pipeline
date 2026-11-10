from __future__ import annotations

import json

import numpy as np
import pytest
from shapely.geometry import LineString, Point, box
from trimesh import Trimesh

from memorymap_pipeline.config import DEFAULT_CONFIG
from memorymap_pipeline.map_frame import MapFrame
from memorymap_pipeline.roads import (
    _extrude_road_polygon,
    download_and_build_roads,
    resolve_road_style,
)


def _indexed_recovery_unavailable(*args):
    raise ValueError("Indexed recovery unavailable in this legacy fallback test")


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("radius", [None, 500.0])
def test_download_retries_actual_servers_and_restores_settings(monkeypatch, legacy, radius):
    import sys
    from types import SimpleNamespace

    import geopandas as gpd

    from memorymap_pipeline.roads import OVERPASS_ENDPOINTS

    setting = "overpass_endpoint" if legacy else "overpass_url"
    settings = SimpleNamespace(**{setting: "https://original.example/api"})
    attempts = []

    def graph(*args, **kwargs):
        attempts.append((getattr(settings, setting), args, kwargs))
        if len(attempts) == 1:
            raise ConnectionError("server unavailable")
        return object()

    ox = SimpleNamespace(settings=settings, graph_from_bbox=graph, graph_from_point=graph,
                         graph_to_gdfs=lambda *args, **kwargs: gpd.GeoDataFrame())
    monkeypatch.setitem(sys.modules, "osmnx", ox)
    stats = {}
    result = download_and_build_roads(
        bbox=(32.7, 32.9, -96.9, -96.7), center_lat=32.8, center_lon=-96.8,
        transform={}, road_types=["residential"], road_widths={}, road_height_mm=.8,
        acquisition_stats=stats, radius_m=radius,
    )
    assert result == (None, None)
    expected = [url if legacy else url.removesuffix("/interpreter")
                for url in OVERPASS_ENDPOINTS[:2]]
    assert [attempt[0] for attempt in attempts] == expected
    assert getattr(settings, setting) == "https://original.example/api"
    if radius is not None:
        assert attempts[0][1] == ((32.8, -96.8),)
        assert attempts[0][2]["dist"] == radius
    elif legacy:
        assert attempts[0][2] == {"north": 32.9, "south": 32.7, "east": -96.7,
                                  "west": -96.9, "network_type": "all"}
    else:
        assert attempts[0][1] == ((-96.9, 32.7, -96.7, 32.9),)
    assert stats["state"] == "empty"
    assert "error" not in stats
    assert "traceback" not in stats
    assert stats["attempts"][0]["error"] == "server unavailable"


def test_download_failure_retains_cause_and_restores_settings(monkeypatch):
    import sys
    from types import SimpleNamespace

    from memorymap_pipeline.roads import OVERPASS_ENDPOINTS

    settings = SimpleNamespace(overpass_url="https://original.example/api")

    def fail(*args, **kwargs):
        raise ConnectionError("DNS lookup failed")

    monkeypatch.setitem(sys.modules, "osmnx", SimpleNamespace(
        settings=settings, graph_from_point=fail,
    ))
    stats = {}
    assert download_and_build_roads(
        bbox=None, center_lat=32.8, center_lon=-96.8, radius_m=500,
        transform={}, road_types=[], road_widths={}, road_height_mm=.8,
        acquisition_stats=stats,
    ) == (None, None)
    assert stats["state"] == "failed"
    assert stats["error"] == "DNS lookup failed"
    assert "ConnectionError: DNS lookup failed" in stats["traceback"]
    assert len(stats["attempts"]) == len(OVERPASS_ENDPOINTS)
    assert settings.overpass_url == "https://original.example/api"


def test_urban_road_style_matches_existing_geometry_defaults() -> None:
    style = resolve_road_style("urban")

    assert style.road_types == tuple(DEFAULT_CONFIG["road_types"])
    assert dict(style.road_widths_mm) == DEFAULT_CONFIG["road_widths"]
    assert style.visible_height_mm == DEFAULT_CONFIG["road_height"]
    assert style.terrain_smoothing_types == tuple(
        DEFAULT_CONFIG["road_terrain_smoothing_types"]
    )


def test_landscape_road_style_is_restrained_and_smooths_every_retained_road() -> None:
    style = resolve_road_style("landscape")

    assert style.road_types == (
        "motorway",
        "motorway_link",
        "trunk",
        "trunk_link",
        "primary",
        "primary_link",
    )
    assert dict(style.road_widths_mm) == {
        "motorway": 1.4,
        "motorway_link": 1.1,
        "trunk": 1.2,
        "trunk_link": 1.0,
        "primary": 1.0,
        "primary_link": 0.8,
    }
    assert style.visible_height_mm == 0.4
    assert style.terrain_smoothing_types == style.road_types
    assert style.road_types == tuple(DEFAULT_CONFIG["landscape_road_types"])
    assert dict(style.road_widths_mm) == DEFAULT_CONFIG["landscape_road_widths"]
    assert style.visible_height_mm == DEFAULT_CONFIG["landscape_road_height"]
    assert style.terrain_smoothing_types == tuple(
        DEFAULT_CONFIG["landscape_road_terrain_smoothing_types"]
    )


def test_road_style_resolver_rejects_unknown_profile() -> None:
    with pytest.raises(ValueError, match="Unsupported style profile: trail"):
        resolve_road_style("trail")


def test_urban_defaults_keep_cycleways_but_not_access_tracks() -> None:
    assert "cycleway" in DEFAULT_CONFIG["road_types"]
    assert "track" not in DEFAULT_CONFIG["road_types"]
    assert DEFAULT_CONFIG["excluded_road_service_types"] == ["parking_aisle"]
    assert DEFAULT_CONFIG["excluded_road_access"] == []


def test_major_highways_mark_their_mesh_for_terrain_smoothing(tmp_path) -> None:
    roads_file = tmp_path / "major-road.geojson"
    roads_file.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"highway": "motorway"},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [
                                [-95.371, 29.760],
                                [-95.369, 29.760],
                            ],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    frame = MapFrame(
        center_lat=29.760,
        center_lon=-95.370,
        coverage_width_m=300.0,
        coverage_height_m=200.0,
        print_width_mm=120.0,
        print_height_mm=90.0,
        margin_mm=5.0,
    )

    _roads, mesh = download_and_build_roads(
        bbox=None,
        center_lat=frame.center_lat,
        center_lon=frame.center_lon,
        transform={"map_frame": frame},
        road_types=["motorway"],
        road_widths={"motorway": 2.4},
        road_height_mm=0.8,
        map_width_mm=frame.print_width_mm,
        map_height_mm=frame.print_height_mm,
        margin_mm=frame.margin_mm,
        roads_file=str(roads_file),
        terrain_smoothing_types=["motorway"],
    )

    assert mesh is not None
    region = mesh.metadata.get("terrain_smoothing_region")
    assert region is not None
    assert region.covers(Point(frame.print_width_mm / 2.0, frame.print_height_mm / 2.0))
    corridors = mesh.metadata.get("terrain_profile_corridors")
    assert corridors is not None
    assert len(corridors) == 1
    assert corridors[0].classification == "motorway"
    assert corridors[0].width_mm == 2.4
    assert corridors[0].region.covers(
        Point(frame.print_width_mm / 2.0, frame.print_height_mm / 2.0)
    )


def test_only_parking_aisles_are_filtered_from_urban_service_roads(
    tmp_path,
) -> None:
    roads_file = tmp_path / "urban-roads.geojson"
    roads_file.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"highway": "residential"},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [
                                [-95.371, 29.7597],
                                [-95.369, 29.7597],
                            ],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {
                            "highway": "service",
                            "service": "parking_aisle",
                        },
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [
                                [-95.371, 29.7600],
                                [-95.369, 29.7600],
                            ],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {
                            "highway": "residential",
                            "access": "private",
                        },
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [
                                [-95.371, 29.7603],
                                [-95.369, 29.7603],
                            ],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {
                            "highway": "service",
                            "service": "alley",
                        },
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [
                                [-95.371, 29.7606],
                                [-95.369, 29.7606],
                            ],
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    frame = MapFrame(
        center_lat=29.76015,
        center_lon=-95.370,
        coverage_width_m=300.0,
        coverage_height_m=180.0,
        print_width_mm=120.0,
        print_height_mm=90.0,
        margin_mm=5.0,
    )

    roads, mesh = download_and_build_roads(
        bbox=None,
        center_lat=frame.center_lat,
        center_lon=frame.center_lon,
        transform={"map_frame": frame},
        road_types=["residential", "service"],
        road_widths={"residential": 1.1, "service": 0.8},
        road_height_mm=0.8,
        map_width_mm=frame.print_width_mm,
        map_height_mm=frame.print_height_mm,
        margin_mm=frame.margin_mm,
        roads_file=str(roads_file),
        excluded_service_types=DEFAULT_CONFIG["excluded_road_service_types"],
        excluded_access=DEFAULT_CONFIG["excluded_road_access"],
    )

    assert roads is not None
    assert mesh is not None

    def mapped_point(latitude: float) -> Point:
        coordinate = frame.transform_lonlat(
            np.asarray([latitude]),
            np.asarray([-95.370]),
        )[0]
        return Point(float(coordinate[0]), float(coordinate[1]))

    assert roads.covers(mapped_point(29.7597))
    assert not roads.covers(mapped_point(29.7600))
    assert roads.covers(mapped_point(29.7603))
    assert roads.covers(mapped_point(29.7606))


def test_road_layer_keeps_valid_parts_when_one_polygon_extrusion_fails(
    tmp_path, monkeypatch
) -> None:
    roads_file = tmp_path / "roads.geojson"
    roads_file.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"highway": "residential"},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [
                                [-95.371, 29.760],
                                [-95.369, 29.760],
                            ],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {"highway": "residential"},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [
                                [-95.371, 29.761],
                                [-95.369, 29.761],
                            ],
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    frame = MapFrame(
        center_lat=29.7605,
        center_lon=-95.370,
        coverage_width_m=400.0,
        coverage_height_m=300.0,
        print_width_mm=120.0,
        print_height_mm=90.0,
        margin_mm=5.0,
    )

    calls = {"count": 0}

    def _fake_extrude(*_args, **_kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise ValueError("degenerate polygon")
        return Trimesh(
            vertices=np.array(
                [
                    [0.0, 0.0, 0.0],
                    [1.0, 0.0, 0.0],
                    [1.0, 1.0, 0.0],
                    [0.0, 1.0, 0.0],
                    [0.0, 0.0, 1.0],
                    [1.0, 0.0, 1.0],
                    [1.0, 1.0, 1.0],
                    [0.0, 1.0, 1.0],
                ],
            ),
            faces=np.array(
                [
                    [0, 2, 1],
                    [0, 3, 2],
                    [4, 5, 6],
                    [4, 6, 7],
                    [0, 1, 5],
                    [0, 5, 4],
                    [1, 2, 6],
                    [1, 6, 5],
                    [2, 3, 7],
                    [2, 7, 6],
                    [3, 0, 4],
                    [3, 4, 7],
                ]
            ),
            process=False,
        )

    monkeypatch.setattr("memorymap_pipeline.roads.route_mesh_from_polygon", _fake_extrude)

    _roads, mesh = download_and_build_roads(
        bbox=None,
        center_lat=frame.center_lat,
        center_lon=frame.center_lon,
        transform={"map_frame": frame},
        road_types=["residential"],
        road_widths={"residential": 1.1},
        road_height_mm=0.8,
        map_width_mm=frame.print_width_mm,
        map_height_mm=frame.print_height_mm,
        margin_mm=frame.margin_mm,
        roads_file=str(roads_file),
    )

    assert calls["count"] >= 2
    assert mesh is not None


def test_dense_road_polygon_is_simplified_before_spatial_subdivision(monkeypatch):
    monkeypatch.setattr("memorymap_pipeline.roads._extrude_indexed_road_polygon", _indexed_recovery_unavailable)
    x = np.linspace(0.0, 100.0, 3_000)
    centerline = LineString(
        np.column_stack((x, 20.0 + 4.0 * np.sin(x) + 0.001 * np.sin(x * 50.0)))
    )
    polygon = centerline.buffer(0.8, resolution=8)
    original_vertices = len(polygon.exterior.coords)
    attempted_vertices = []

    def accept_only_simplified(candidate, height_mm, z_offset=0.0):
        attempted_vertices.append(len(candidate.exterior.coords))
        if len(candidate.exterior.coords) >= original_vertices:
            raise ValueError("synthetic dense-boundary failure")
        return Trimesh(
            vertices=np.array(
                [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]],
                dtype=float,
            ),
            faces=np.array(
                [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]],
                dtype=int,
            ),
            process=True,
        )

    monkeypatch.setattr(
        "memorymap_pipeline.roads.route_mesh_from_polygon",
        accept_only_simplified,
    )

    meshes = _extrude_road_polygon(
        polygon,
        height_mm=0.8,
        z_offset=-0.2,
    )

    assert len(meshes) == 1
    assert attempted_vertices[0] == original_vertices
    assert attempted_vertices[1] < original_vertices


def test_route_priority_removes_road_material_with_clearance(tmp_path) -> None:
    roads_file = tmp_path / "crossing-road.geojson"
    roads_file.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"highway": "primary"},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [
                                [-95.371, 29.760],
                                [-95.369, 29.760],
                            ],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    frame = MapFrame(
        center_lat=29.760,
        center_lon=-95.370,
        coverage_width_m=300.0,
        coverage_height_m=200.0,
        print_width_mm=120.0,
        print_height_mm=90.0,
        margin_mm=5.0,
    )
    route_crossing = box(58.0, 5.0, 62.0, 85.0)
    roads, mesh = download_and_build_roads(
        bbox=None,
        center_lat=frame.center_lat,
        center_lon=frame.center_lon,
        transform={"map_frame": frame},
        road_types=["primary"],
        road_widths={"primary": 2.0},
        road_height_mm=0.8,
        map_width_mm=frame.print_width_mm,
        map_height_mm=frame.print_height_mm,
        margin_mm=frame.margin_mm,
        roads_file=str(roads_file),
        priority_region=route_crossing,
    )

    assert roads is not None
    assert roads.intersection(route_crossing.buffer(0.02)).area == pytest.approx(0.0)
    assert mesh is not None and mesh.is_watertight


def test_large_connected_road_polygon_is_subdivided_after_extrusion_failure(
    monkeypatch,
) -> None:
    monkeypatch.setattr("memorymap_pipeline.roads._extrude_indexed_road_polygon", _indexed_recovery_unavailable)
    calls = []
    successful_areas = []

    def _fake_extrude(polygon, *, height_mm, z_offset):
        calls.append(polygon.area)
        if polygon.area > 600.0:
            raise ValueError("polygon is too complex to triangulate")
        successful_areas.append(polygon.area)
        mesh = Trimesh(
            vertices=np.array(
                [
                    [0.0, 0.0, 0.0],
                    [1.0, 0.0, 0.0],
                    [1.0, 1.0, 0.0],
                    [0.0, 1.0, 0.0],
                    [0.0, 0.0, 1.0],
                    [1.0, 0.0, 1.0],
                    [1.0, 1.0, 1.0],
                    [0.0, 1.0, 1.0],
                ],
            ),
            faces=np.array(
                [
                    [0, 2, 1],
                    [0, 3, 2],
                    [4, 5, 6],
                    [4, 6, 7],
                    [0, 1, 5],
                    [0, 5, 4],
                    [1, 2, 6],
                    [1, 6, 5],
                    [2, 3, 7],
                    [2, 7, 6],
                    [3, 0, 4],
                    [3, 4, 7],
                ]
            ),
            process=False,
        )
        mesh.apply_translation((polygon.centroid.x, polygon.centroid.y, z_offset))
        return mesh

    monkeypatch.setattr("memorymap_pipeline.roads.route_mesh_from_polygon", _fake_extrude)

    meshes = _extrude_road_polygon(
        box(0.0, 0.0, 100.0, 80.0),
        height_mm=0.8,
        z_offset=1.4,
    )

    assert calls[0] == 8000.0
    assert len(meshes) == 16
    assert len(successful_areas) == len(meshes)
    assert all(area <= 600.0 for area in successful_areas)


def test_hidden_residential_street_remains_a_grouping_barrier(tmp_path):
    file=tmp_path/"roads.geojson"
    file.write_text(json.dumps({"type":"FeatureCollection","features":[{"type":"Feature","properties":{"highway":"residential"},"geometry":{"type":"LineString","coordinates":[[-95.371,29.760],[-95.369,29.760]]}}]}),encoding="utf-8")
    frame=MapFrame(center_lat=29.760,center_lon=-95.370,coverage_width_m=300,coverage_height_m=200,print_width_mm=120,print_height_mm=90,margin_mm=0)
    barriers=[]
    visible,mesh=download_and_build_roads(bbox=None,center_lat=frame.center_lat,center_lon=frame.center_lon,transform={"map_frame":frame},road_types=[],road_widths={"residential":.4},road_height_mm=.4,map_width_mm=120,map_height_mm=90,margin_mm=0,roads_file=str(file),barrier_types=["residential"],barrier_polygons=barriers)
    assert visible is None and mesh is None
    assert len(barriers)==1 and barriers[0].covers(Point(60,45))
