import json
import os
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest

from memorymap_pipeline import generation
from memorymap_pipeline.generation_cache import GenerationCache
from memorymap_pipeline.gpx_loader import load_route_from_gpx
from memorymap_pipeline.map_frame import MapFrame
from memorymap_pipeline.terrain import ElevationGrid

FIXTURES = Path(__file__).parent / "fixtures"


def request(tmp_path):
    return generation.GenerationRequest(
        route=load_route_from_gpx(FIXTURES / "frame_route.gpx"),
        frame=MapFrame(29.76, -95.37, 180, 140, 120, 90, 5),
        output_path=tmp_path / "initial.3mf",
        map_style="cityscape",
        roads_file=FIXTURES / "frame_roads.geojson",
        buildings_file=FIXTURES / "frame_buildings.geojson",
        config={"water_enabled": False, "building_height_mode": "proportional"},
    )


def assert_same_geometry(first, second):
    assert first.meshes.keys() == second.meshes.keys()
    for name in first.meshes:
        np.testing.assert_array_equal(first.meshes[name].vertices, second.meshes[name].vertices)
        np.testing.assert_array_equal(first.meshes[name].faces, second.meshes[name].faces)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("colors", set()),
        ("route_height", {"route"}),
        ("route_width", {"route", "roads", "buildings"}),
        ("roads", {"roads", "buildings"}),
        ("buildings", {"buildings"}),
        ("frame", {"surface", "route", "roads", "buildings", "road_source"}),
    ],
)
def test_updates_reuse_only_independent_layers_and_match_fresh_export(
    tmp_path, monkeypatch, change, expected
):
    monkeypatch.setattr(generation, "_configure_packaged_networking", lambda: None)
    initial = request(tmp_path)
    cache = GenerationCache()
    first = generation.generate_memory_map(initial, cache=cache)
    changed = replace(initial, output_path=tmp_path / "updated.3mf", config=dict(initial.config))
    if change == "colors":
        changed.config.update(
            layer_colors={"route": "#123456", "base": "#ABCDEF"},
            finish="Gallery",
            route_accent="Custom",
        )
    elif change == "route_height":
        changed.route_height_mm = 5.0
    elif change == "route_width":
        changed.route_width_mm = 2.0
    elif change == "roads":
        changed.config["road_class_widths_mm"] = {"main": 1.2, "local": 0.7}
    elif change == "buildings":
        changed.config["building_height_multiplier"] = 2.0
    elif change == "frame":
        changed.frame = replace(initial.frame, center_lon=-95.37001)

    # Reused layers must never invoke their expensive generation functions.
    originals = {}
    for stage, name in {
        "surface": "build_base_plate",
        "route": "_route_mesh",
        "roads": "download_and_build_roads",
        "buildings": "download_and_build_buildings",
    }.items():
        if stage not in expected:
            originals[name] = getattr(generation, name)

            def forbidden(*args, _stage=stage, **kwargs):
                pytest.fail(f"Unexpected {_stage} rebuild")

            monkeypatch.setattr(generation, name, forbidden)
    updated = generation.generate_memory_map(changed, cache=cache)
    assert set(cache.built) == expected
    if change in {"route_width", "roads"}:
        assert "road_source" in cache.reused
    if change == "colors":
        assert_same_geometry(first, updated)
        assert updated.route_mesh.visual.face_colors[0, :3].tolist() == [18, 52, 86]
    if change == "route_height":
        assert updated.route_mesh.bounds[1, 2] == pytest.approx(5.0)
        for name in ("base", "roads_motorways", "roads_main", "roads_local", "buildings"):
            if name in first.meshes:
                np.testing.assert_array_equal(
                    first.meshes[name].vertices, updated.meshes[name].vertices
                )
    for name, original in originals.items():
        monkeypatch.setattr(generation, name, original)
    fresh = generation.generate_memory_map(replace(changed, output_path=tmp_path / "fresh.3mf"))
    assert_same_geometry(updated, fresh)
    audit = json.loads(updated.output_path.with_suffix(".audit.json").read_text())
    assert audit["model_sha256"] == sha256(updated.output_path.read_bytes()).hexdigest()
    assert audit["statistics"]["regeneration"]["built"] == cache.built


def test_terrain_and_water_support_survive_route_height_update(tmp_path, monkeypatch):
    monkeypatch.setattr(generation, "_configure_packaged_networking", lambda: None)
    base = request(tmp_path)
    base.map_style = "terrain"
    base.include_buildings = False
    base.config.update(ground_cover_mode="off", terrain_grid_size=8, water_enabled=False)
    base.elevation_grid = ElevationGrid(
        np.arange(64).reshape(8, 8), 29.7, 29.8, -95.4, -95.3, "fixture"
    )
    cache = GenerationCache()
    first = generation.generate_memory_map(base, cache=cache)
    changed = replace(base, route_height_mm=5.0, output_path=tmp_path / "terrain-update.3mf")
    updated = generation.generate_memory_map(changed, cache=cache)
    assert cache.built == ["route"]
    np.testing.assert_array_equal(first.base_mesh.vertices, updated.base_mesh.vertices)
    fresh = generation.generate_memory_map(
        replace(changed, output_path=tmp_path / "terrain-fresh.3mf")
    )
    assert_same_geometry(updated, fresh)


def test_cache_owns_meshes_and_full_rebuild_discards_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(generation, "_configure_packaged_networking", lambda: None)
    initial = request(tmp_path)
    cache = GenerationCache()
    first = generation.generate_memory_map(initial, cache=cache)
    expected = first.route_mesh.vertices.copy()
    first.route_mesh.vertices += 100
    reused = generation.generate_memory_map(
        replace(initial, output_path=tmp_path / "reuse.3mf"), cache=cache
    )
    np.testing.assert_array_equal(reused.route_mesh.vertices, expected)
    cache.clear()
    generation.generate_memory_map(
        replace(initial, output_path=tmp_path / "rebuild.3mf"), cache=cache
    )
    assert set(cache.built) == {"surface", "route", "roads", "buildings", "road_source"}
    assert not cache.reused


def test_failure_does_not_publish_or_poison_previous_layers(tmp_path, monkeypatch):
    monkeypatch.setattr(generation, "_configure_packaged_networking", lambda: None)
    initial = request(tmp_path)
    cache = GenerationCache()
    first = generation.generate_memory_map(initial, cache=cache)
    original = generation.download_and_build_roads

    def fail(**kwargs):
        raise RuntimeError("road processing failed")

    monkeypatch.setattr(generation, "download_and_build_roads", fail)
    changed = replace(initial, route_width_mm=3.0, output_path=tmp_path / "failed.3mf")
    with pytest.raises(generation.LayerGenerationError):
        generation.generate_memory_map(changed, cache=cache)
    assert not changed.output_path.exists()
    monkeypatch.setattr(generation, "download_and_build_roads", original)
    recovered = generation.generate_memory_map(
        replace(initial, output_path=tmp_path / "recovered.3mf"), cache=cache
    )
    assert_same_geometry(first, recovered)


def test_width_update_does_not_read_roads_again(tmp_path, monkeypatch):
    import geopandas as gpd

    monkeypatch.setattr(generation, "_configure_packaged_networking", lambda: None)
    initial = request(tmp_path)
    cache = GenerationCache()
    generation.generate_memory_map(initial, cache=cache)
    original = gpd.read_file

    def read(path, *args, **kwargs):
        if Path(path).resolve() == initial.roads_file.resolve():
            pytest.fail("Width update reacquired roads")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(gpd, "read_file", read)
    changed = replace(initial, route_width_mm=2.0, output_path=tmp_path / "width.3mf")
    generation.generate_memory_map(changed, cache=cache)


def test_city_relief_route_height_preserves_grouped_buildings(tmp_path, monkeypatch):
    monkeypatch.setattr(generation, "_configure_packaged_networking", lambda: None)
    initial = request(tmp_path)
    initial.config.update(building_appearance_mode="city_relief")
    initial.water_polygons = []
    initial.open_space_polygons = []
    cache = GenerationCache()
    first = generation.generate_memory_map(initial, cache=cache)
    changed = replace(initial, route_height_mm=5.0, output_path=tmp_path / "city-update.3mf")
    updated = generation.generate_memory_map(changed, cache=cache)
    assert cache.built == ["route"]
    np.testing.assert_array_equal(first.buildings_mesh.vertices, updated.buildings_mesh.vertices)
    fresh = generation.generate_memory_map(
        replace(changed, output_path=tmp_path / "city-fresh.3mf")
    )
    assert_same_geometry(updated, fresh)


def test_unknown_setting_and_changed_source_content_invalidate_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(generation, "_configure_packaged_networking", lambda: None)
    initial = request(tmp_path)
    initial.roads_file = tmp_path / "roads.geojson"
    initial.roads_file.write_bytes((FIXTURES / "frame_roads.geojson").read_bytes())
    cache = GenerationCache()
    generation.generate_memory_map(initial, cache=cache)
    # Even a future, currently unused option must default to a complete rebuild.
    changed = replace(
        initial,
        output_path=tmp_path / "future.3mf",
        config={**initial.config, "future_geometry_setting": 1},
    )
    generation.generate_memory_map(changed, cache=cache)
    assert {"surface", "route", "roads", "buildings"} <= set(cache.built)
    assert "road_source" in cache.reused
    # Identity is based on file contents, not just path or file size.
    stamp = initial.roads_file.stat()
    content = initial.roads_file.read_bytes()
    changed_content = content.replace(b"-95.3712", b"-95.3713", 1)
    assert changed_content != content and len(changed_content) == len(content)
    initial.roads_file.write_bytes(changed_content)
    os.utime(initial.roads_file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    generation.generate_memory_map(
        replace(changed, output_path=tmp_path / "source.3mf"), cache=cache
    )
    assert set(cache.built) == {"surface", "route", "roads", "buildings", "road_source"}
