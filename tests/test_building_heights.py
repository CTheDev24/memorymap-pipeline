"""Physical geometry and persistence contracts for opt-in height controls."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from shapely.geometry import box

from memorymap_pipeline.building_heights import BuildingHeightPolicy
from memorymap_pipeline.buildings import download_and_build_buildings
from memorymap_pipeline.desktop.project import DesktopProject
from memorymap_pipeline.map_frame import MapFrame
from memorymap_pipeline.mesh import build_base_plate
from memorymap_pipeline.printability import audit_printability


def generate(tmp_path, policy, tags=None, polygons=None, **kwargs):
    frame = MapFrame(38.8719, -77.0563, 3000, 3000, 100, 100)
    tags = tags or [{"building": "yes", "height": 23.5}]
    polygons = polygons or [box(30, 30, 50, 50)] * len(tags)
    features = []
    for i, (polygon, properties) in enumerate(zip(polygons, tags)):
        xy = np.asarray(polygon.exterior.coords)
        lat, lon = frame.print_to_lonlat(xy[:, 0], xy[:, 1])
        features.append({"type": "Feature", "properties": {"id": str(i), **properties},
                         "geometry": {"type": "Polygon", "coordinates": [list(zip(lon, lat))]}})
    path = tmp_path / "heights.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    records, stats = [], {}
    _, mesh = download_and_build_buildings(
        bbox=None, center_lat=frame.center_lat, center_lon=frame.center_lon,
        transform={"map_frame": frame}, map_width_mm=100, map_height_mm=100, margin_mm=0,
        buildings_file=str(path), height_policy=policy, diagnostics=records,
        generalization_stats=stats, z_offset=-.2, embed_depth_mm=.2, **kwargs,
    )
    assert mesh is not None and mesh.is_watertight and mesh.is_winding_consistent
    return mesh, records, stats


@pytest.mark.parametrize('kwargs', [
    {"mode": "guess"}, {"multiplier": 0}, {"multiplier": float('nan')},
    {"maximum_mm": float('inf')}, {"minimum_mm": 0}, {"minimum_mm": 3, "maximum_mm": 2},
])
def test_invalid_height_policy_rejected(kwargs):
    with pytest.raises(ValueError):
        BuildingHeightPolicy(**kwargs)


@pytest.mark.parametrize('policy, expected', [
    (BuildingHeightPolicy('proportional'), 23.5 / 30),
    (BuildingHeightPolicy('proportional', 2), 47 / 30),
    (BuildingHeightPolicy('proportional', 1, 1.2), 1.2),
    (BuildingHeightPolicy('proportional', 2, None, 1.3), 1.3),
])
def test_proportional_top_includes_roof_and_excludes_embed(tmp_path, policy, expected):
    mesh, records, _ = generate(tmp_path, policy, [
        {'building': 'yes', 'height': 23.5, 'roof:shape': 'gabled', 'roof:height': 3},
    ])
    assert mesh.bounds[1, 2] == pytest.approx(expected)
    assert mesh.bounds[0, 2] == pytest.approx(-.2)
    assert audit_printability({'base': build_base_plate(100, 100, 1.6), 'buildings': mesh}).printable
    assert records[0]['height_control']['effective_tops_mm'] == pytest.approx([expected])


def test_relief_multiplier_and_limits_are_applied_after_legacy_mapping(tmp_path):
    baseline, _, _ = generate(tmp_path, BuildingHeightPolicy())
    changed, _, _ = generate(tmp_path, BuildingHeightPolicy(multiplier=.5, maximum_mm=2))
    assert changed.bounds[1, 2] == pytest.approx(min(2, baseline.bounds[1, 2] * .5))
    assert changed.bounds[:, :2] == pytest.approx(baseline.bounds[:, :2])


def test_limits_scale_parent_part_assembly_together_and_preserve_support(tmp_path):
    tags = [{'building:part': 'yes', 'height': 12},
            {'building:part': 'yes', 'height': 24, 'min_height': 12}]
    mesh, records, stats = generate(tmp_path, BuildingHeightPolicy('proportional', 1, 1.2), tags)
    assert mesh.bounds[1, 2] == pytest.approx(1.2)
    assert records[0]['height_control']['assembly_id'] == records[1]['height_control']['assembly_id']
    assert records[0]['height_control']['effective_tops_mm'] == pytest.approx([.6])
    assert records[1]['height_control']['effective_tops_mm'] == pytest.approx([1.2])
    assert stats['height_controls']['raised_assemblies'] == 1
    assert audit_printability({'base': build_base_plate(100, 100, 1.6), 'buildings': mesh}).printable


def test_stadium_recipe_obeys_final_envelope(tmp_path):
    mesh, records, _ = generate(tmp_path, BuildingHeightPolicy('proportional', 2, None, 1.5),
                                [{'building': 'stadium', 'height': 30}],
                                [box(20, 20, 80, 70)])
    assert mesh.bounds[1, 2] == pytest.approx(1.5)
    assert records[0]['height_control']['recipe_adapter'] == 'whole_recipe_envelope'
    assert audit_printability({'base': build_base_plate(100, 100, 1.6), 'buildings': mesh}).printable


def test_project_height_roundtrip_and_legacy_defaults():
    project = DesktopProject(MapFrame(0, 0, 1000, 1000, 100, 100),
                             building_height_mode='proportional', building_height_multiplier=2,
                             building_height_min_mm=.8, building_height_max_mm=3, color_preset="urban-classic")
    assert DesktopProject.from_json(project.to_json()) == project
    old = project.to_dict()
    old['version'] = 2
    restored = DesktopProject.from_dict(old)
    assert restored.building_height_mode == 'architectural_relief'
    assert restored.building_height_multiplier == 1
    assert restored.building_height_min_mm is None and restored.building_height_max_mm is None


def test_completed_generation_uses_its_snapshot_despite_later_edits(desktop_window, tmp_path):
    window = desktop_window
    revision = window._height_revision
    window._generation_height_revision = revision
    window._generation_layer_colors = dict(window.layer_colors)
    window.route_width.setValue(2.0)
    output = tmp_path / "completed.3mf"
    output.write_bytes(b"generated with captured settings")
    window.set_result(str(output))
    assert window.result_path == output and window.save.isEnabled()
    assert window._result_height_revision == revision
    assert window._height_revision != revision
    assert "Inputs changed" in window.warnings.toPlainText()


@pytest.fixture
def desktop_window(monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtWidgets import QApplication, QWidget

    import memorymap_pipeline.desktop.window as ui

    class Page(QObject):
        def setWebChannel(self, channel):
            pass
        def runJavaScript(self, script):
            pass

    class WebView(QWidget):
        loadFinished = Signal(bool)
        def __init__(self):
            super().__init__()
            self._page = Page(self)
            self.html = ""
        def page(self):
            return self._page
        def settings(self):
            return SimpleNamespace(setAttribute=lambda *_args: None)
        def setHtml(self, html, *_args):
            self.html = html

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(ui, "QWebEngineView", WebView)
    window = ui.MemoryMapWindow()
    yield window
    window.close()
    window.deleteLater()
    app.processEvents()


def test_desktop_restores_height_settings_and_keeps_generated_result(desktop_window, tmp_path):
    from pathlib import Path

    from memorymap_pipeline.gpx_loader import load_route_from_gpx
    window = desktop_window
    route_path = Path("tests/fixtures/frame_route.gpx")
    route = load_route_from_gpx(route_path)
    project = DesktopProject(
        MapFrame(29.76, -95.37, 1000, 1400, 190, 240), gpx_path=str(route_path.resolve()),
        building_height_mode="proportional", building_height_multiplier=2.35,
        building_height_min_mm=.85, building_height_max_mm=2.15, color_preset="urban-classic",
    )
    window._apply_project(project, route_path, route)
    saved = window._project_state()
    assert saved.building_height_multiplier == 2.35
    assert saved.building_height_min_mm == .85
    assert saved.building_height_max_mm == 2.15
    assert saved.frame == project.frame and window.portrait.isChecked()
    assert not window.building_max_height.isEnabled()
    assert window.building_height_min.minimum() == .01
    assert window.building_height_multiplier.minimum() == .01
    assert window._generation_config_payload()["building_height_mode"] == "proportional"
    output = tmp_path / "result.3mf"
    output.write_bytes(b"previous model")
    window._generation_height_revision = window._height_revision
    window.set_result(str(output))
    assert window.save.isEnabled()
    window.building_height_multiplier.setValue(1)
    assert window.save.isEnabled()
    assert window.generate.text() == "Update changed layers"
    assert "generated map can be saved" in window.progress.format()
    window.building_height_min.setValue(3)
    with pytest.raises(ValueError, match="Minimum"):
        window._generation_config_payload()
    window._reset_building_heights()
    assert window._height_config() == BuildingHeightPolicy().config()
    assert window.save.isEnabled()


def test_desktop_map_styles_restore_per_style_settings_and_hide_unrelated_controls(desktop_window):
    window = desktop_window
    assert window.map_style.currentData() == "cityscape"
    assert window.flat_border.isHidden() and window.route_layer_height.isHidden()
    window.building_height_multiplier.setValue(2.35)
    window.road_width_controls["local"].setValue(.9)
    window.map_style.setCurrentIndex(window.map_style.findData("street_grid"))
    assert not window.buildings_layer.isChecked()
    assert window.building_box.isHidden() and window.height_box.isHidden()
    assert window._generation_config_payload()["adaptive_streets"]
    window.road_width_controls["local"].setValue(.65)
    window.map_style.setCurrentIndex(window.map_style.findData("terrain"))
    assert window.terrain_layer.isChecked()
    assert window.style_profile.currentData() == "landscape"
    assert window.road_width_box.isHidden() and not window.terrain_box.isHidden()
    window.map_style.setCurrentIndex(window.map_style.findData("cityscape"))
    assert window.buildings_layer.isChecked() and not window.terrain_layer.isChecked()
    assert window.building_height_multiplier.value() == 2.35
    assert window.road_width_controls["local"].value() == .9
    window.map_style.setCurrentIndex(window.map_style.findData("street_grid"))
    assert window.road_width_controls["local"].value() == .65


def test_desktop_road_width_change_keeps_completed_snapshot(desktop_window, tmp_path):
    window = desktop_window
    output = tmp_path / "previous.3mf"
    output.write_bytes(b"previous model")
    window._generation_height_revision = window._height_revision
    window.road_width_controls["local"].setValue(.7)
    window.set_result(str(output))
    assert window.save.isEnabled()
    assert window.result_path == output
    assert "Inputs changed" in window.warnings.toPlainText()


def test_layer_updates_preserve_preview_and_explicit_rebuild_clears_cache(desktop_window, tmp_path, monkeypatch):
    window = desktop_window
    output = tmp_path / "previous.3mf"
    output.write_bytes(b"previous model")
    window._generation_height_revision = window._height_revision
    window.set_result(str(output))
    window.preview_view.setHtml("existing preview")
    window.route_height.setCurrentIndex(window.route_height.findData(5.0))
    assert window.preview_view.html == "existing preview"
    assert window.warnings.toPlainText().count("Inputs changed.") == 1
    assert window.generate.text() == "Update changed layers"
    assert window.save.isEnabled()
    revision = window._height_revision
    window._finish_changed()
    assert window._height_revision == revision
    assert window.preview_view.html == "existing preview"
    cache = window._generation_cache
    cache.store("probe", "key", {"value": 1})
    calls = []
    monkeypatch.setattr(window, "request_generation", lambda: calls.append(cache.restore("probe", "key")))
    window._rebuild_all_layers()
    assert calls == [None]


def test_save_after_edits_copies_generated_model_and_matching_audit(desktop_window, tmp_path, monkeypatch):
    from memorymap_pipeline.desktop import window as ui

    window = desktop_window
    old = tmp_path / "generated.3mf"
    old.write_bytes(b"original generated model")
    old.with_suffix(".audit.json").write_text('{"settings":{"route_height_mm":2}}')
    window._generation_height_revision = window._height_revision
    window.set_result(str(old))
    window.route_height.setCurrentIndex(window.route_height.findData(5.0))
    saved = tmp_path / "saved.3mf"
    # A new result can arrive while the Save dialog is open. Save the file that
    # was selected when the dialog opened, together with that file's audit.
    replacement = tmp_path / "replacement.3mf"
    replacement.write_bytes(b"new generated model")
    def choose(*args):
        window.result_path = replacement
        return str(saved), "3MF (*.3mf)"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", choose)
    window.save_result()
    assert saved.read_bytes() == old.read_bytes()
    assert saved.with_suffix(".audit.json").read_bytes() == old.with_suffix(".audit.json").read_bytes()


def test_failed_regeneration_keeps_save_and_preview(desktop_window, tmp_path, monkeypatch):
    from pathlib import Path

    from memorymap_pipeline.desktop import window as ui
    from memorymap_pipeline.gpx_loader import load_route_from_gpx

    window = desktop_window
    route_path = Path("tests/fixtures/frame_route.gpx")
    project = DesktopProject(MapFrame(29.76, -95.37, 180, 140, 120, 90), gpx_path=str(route_path))
    window._apply_project(project, route_path, load_route_from_gpx(route_path))
    old = tmp_path / "successful.3mf"
    old.write_bytes(b"successful map")
    window._generation_height_revision = window._height_revision
    window.set_result(str(old))
    window.preview_view.setHtml("generated preview")
    def invalid_settings():
        assert window.save.isEnabled()
        raise ValueError("Invalid draft settings")
    monkeypatch.setattr(window, "_generation_config_payload", invalid_settings)
    monkeypatch.setattr(ui.QMessageBox, "critical", lambda *args: None)
    window.request_generation()
    assert window.result_path == old and window.save.isEnabled()
    assert window.preview_view.html == "generated preview"
    assert "still available to save" in window.warnings.toPlainText()


def test_colors_update_preview_without_dirtying_geometry(desktop_window, tmp_path, monkeypatch):
    window = desktop_window
    old = tmp_path / "successful.3mf"
    old.write_bytes(b"successful map")
    window._generation_height_revision = window._height_revision
    window.set_result(str(old))
    generated_colors = dict(window._result_layer_colors)
    revision = window._height_revision
    scripts = []
    monkeypatch.setattr(type(window.preview_view.page()), "runJavaScript", lambda self, script: scripts.append(script))
    window.finish.setCurrentIndex((window.finish.currentIndex() + 1) % window.finish.count())
    assert window.layer_colors != generated_colors
    assert scripts and json.dumps(window.layer_colors) in scripts[-1]
    assert window._height_revision == revision
    assert window.save.isEnabled()
    window._apply_palette_to_preview()
    assert json.dumps(window.layer_colors) in scripts[-1]
    assert window._result_layer_colors == generated_colors


def test_save_applies_live_colors_but_not_pending_height(desktop_window, tmp_path, monkeypatch):
    import re
    import zipfile

    from memorymap_pipeline import generation
    from memorymap_pipeline.desktop import window as ui
    from memorymap_pipeline.gpx_loader import load_route_from_gpx

    window = desktop_window
    source = tmp_path / "generated.3mf"
    generation.generate_memory_map(generation.GenerationRequest(
        route=load_route_from_gpx("tests/fixtures/frame_route.gpx"),
        frame=MapFrame(29.76, -95.37, 180, 140, 120, 90, 5), output_path=source,
        include_roads=False, include_buildings=False,
        config={"layer_colors": dict(window.layer_colors)},
    ))
    window._generation_height_revision = window._height_revision
    window.set_result(str(source))
    window.route_height.setCurrentIndex(window.route_height.findData(5.0))
    window.route_accent.setCurrentIndex(window.route_accent.findData("Volt Lime"))
    target = tmp_path / "saved.3mf"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *args: (str(target), "3MF (*.3mf)"))
    monkeypatch.setattr(generation, "generate_memory_map", lambda *args, **kwargs: pytest.fail("Color save regenerated geometry"))
    window.save_result()
    audit = json.loads(target.with_suffix(".audit.json").read_text())
    assert audit["settings"]["layer_colors"]["route"] == "#C7FF00"
    assert audit["statistics"]["route_height_mm"] == 2.0
    def geometry(path):
        with zipfile.ZipFile(path) as archive:
            data = archive.read(next(n for n in archive.namelist() if n.endswith(".model")))
        return re.sub(rb"<basematerials\b.*?</basematerials>", b"", data, flags=re.DOTALL)
    assert geometry(source) == geometry(target)
    assert window.save.isEnabled() and window.result_path == source


def test_cache_is_reused_across_successive_desktop_workers(desktop_window, tmp_path):
    from dataclasses import fields, replace
    from pathlib import Path
    from time import monotonic, sleep

    from PySide6.QtCore import QThread
    from PySide6.QtWidgets import QApplication

    from memorymap_pipeline.desktop.worker import GenerationWorker
    from memorymap_pipeline.generation import GenerationRequest
    from memorymap_pipeline.gpx_loader import load_route_from_gpx

    initial = GenerationRequest(
        route=load_route_from_gpx("tests/fixtures/frame_route.gpx"),
        frame=MapFrame(29.76, -95.37, 180, 140, 120, 90, 5),
        output_path=tmp_path / "initial.3mf", map_style="street_grid",
        include_buildings=False, roads_file=Path("tests/fixtures/frame_roads.geojson"),
    )
    cache = desktop_window._generation_cache
    for request in (initial, replace(initial, route_height_mm=5.0, output_path=tmp_path / "update.3mf")):
        completed, errors = [], []
        thread = QThread()
        worker = GenerationWorker({f.name: getattr(request, f.name) for f in fields(request)}, cache=cache)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(lambda model, preview: completed.append(model))
        worker.failed.connect(errors.append)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.start()
        deadline = monotonic() + 30
        while thread.isRunning() and monotonic() < deadline:
            QApplication.processEvents()
            sleep(.002)
        finished = not thread.isRunning()
        thread.quit()
        thread.wait()
        QApplication.processEvents()
        assert finished and not errors, errors
        assert completed == [str(request.output_path)]
    assert cache.built == ["route"]


def test_terrain_road_context_survives_switch_and_project_roundtrip(desktop_window, tmp_path):
    from pathlib import Path

    from memorymap_pipeline.gpx_loader import load_route_from_gpx

    window = desktop_window
    route_path = Path("tests/fixtures/frame_route.gpx").resolve()
    route = load_route_from_gpx(route_path)
    window._apply_project(DesktopProject(
        MapFrame(29.76, -95.37, 1000, 1400, 240, 190),
        gpx_path=str(route_path), map_style="cityscape",
    ), route_path, route)
    window.map_style.setCurrentIndex(window.map_style.findData("terrain"))
    assert window.roads_layer.isChecked()  # First-visit default.
    window.roads_layer.setChecked(False)
    window.map_style.setCurrentIndex(window.map_style.findData("cityscape"))
    project = window._project_state()
    project.save(tmp_path / "styles.json")
    window._apply_project(DesktopProject.load(tmp_path / "styles.json"), route_path, route)
    window.map_style.setCurrentIndex(window.map_style.findData("terrain"))
    assert not window.roads_layer.isChecked()
    window.map_style.setCurrentIndex(window.map_style.findData("street_grid"))
    assert window.roads_layer.isChecked()
    window.map_style.setCurrentIndex(window.map_style.findData("terrain"))
    assert not window.roads_layer.isChecked()


def test_water_controls_follow_fresh_restored_and_loaded_styles(desktop_window):
    from pathlib import Path

    from memorymap_pipeline.gpx_loader import load_route_from_gpx

    window = desktop_window
    assert window.water_layer.isEnabled()
    assert not window.water_recess.isEnabled()
    window.map_style.setCurrentIndex(window.map_style.findData("terrain"))
    assert window.water_layer.isChecked() and window.water_recess.isEnabled()
    window.map_style.setCurrentIndex(window.map_style.findData("cityscape"))
    window.map_style.setCurrentIndex(window.map_style.findData("terrain"))
    assert window.water_layer.isChecked() and window.water_recess.isEnabled()
    window.water_layer.setChecked(False)
    window.map_style.setCurrentIndex(window.map_style.findData("cityscape"))
    window.map_style.setCurrentIndex(window.map_style.findData("terrain"))
    assert not window.water_recess.isEnabled()
    route_path = Path("tests/fixtures/frame_route.gpx").resolve()
    route = load_route_from_gpx(route_path)
    project = DesktopProject(MapFrame(29.76, -95.37, 1000, 1400, 240, 190),
                             map_style="terrain", include_terrain=True, include_water=True,
                             flat_border_enabled=True, route_layer_height_mm=.12)
    window._apply_project(project, route_path, route)
    assert window.water_layer.isEnabled() and window.water_recess.isEnabled()
    restored = window._project_state()
    assert restored.flat_border_enabled and restored.route_layer_height_mm == .12


@pytest.mark.parametrize("category", ["Cycleways", "Footpaths / tracks"])
def test_local_width_enabled_for_any_member_type(desktop_window, category):
    window = desktop_window
    for name in ("Residential / local streets", "Cycleways", "Footpaths / tracks"):
        window.road_categories[name].setChecked(False)
    width = window.road_width_controls["local"]
    assert not width.isEnabled()
    window.road_categories[category].setChecked(True)
    assert width.isEnabled()
    window.road_categories["Residential / local streets"].setChecked(True)
    window.road_categories["Residential / local streets"].setChecked(False)
    assert width.isEnabled()
    window.road_categories[category].setChecked(False)
    assert not width.isEnabled()
    assert "cycleways" in width.toolTip()


def test_shared_terrain_datum_keeps_stacked_parts_connected(tmp_path):
    tags = [{"building:part": "yes", "height": 12},
            {"building:part": "yes", "height": 24, "min_height": 12}]
    terrain = lambda x, y: .01 * np.asarray(x)
    mesh, records, _ = generate(tmp_path, BuildingHeightPolicy("proportional", 2), tags,
                                [box(30, 30, 60, 60), box(40, 40, 50, 50)], terrain_height_at=terrain)
    assert mesh.bounds[1, 2] == pytest.approx(.3 + 24 / 30 * 2)
    assert mesh.bounds[0, 2] == pytest.approx(.3 - .2)
    assert records[1]["height_control"]["effective_tops_mm"] == pytest.approx([1.6])


def test_replaced_parent_does_not_dilute_final_minimum(tmp_path):
    mesh, records, _ = generate(tmp_path, BuildingHeightPolicy("proportional", 1, 1.2), [
        {"building": "yes", "height": 30}, {"building:part": "yes", "height": 12},
    ])
    assert mesh.bounds[1, 2] == pytest.approx(1.2)
    assert records[1]["height_control"]["effective_tops_mm"] == pytest.approx([1.2])


@pytest.mark.parametrize("mode", ["manual", "print_optimized"])
def test_grouped_buildings_keep_final_limits_and_member_provenance(tmp_path, mode):
    from memorymap_pipeline.print_scale import PrintScaleContext
    frame = MapFrame(38.8719, -77.0563, 3000, 3000, 100, 100)
    mesh, records, _ = generate(
        tmp_path, BuildingHeightPolicy("proportional", 2, .3, .4),
        [{"building": "house", "height": 6}] * 2,
        [box(30, 30, 30.5, 32), box(30.7, 30, 31.2, 32)],
        generalization_mode=mode, print_scale_context=PrintScaleContext.from_frame(frame, {}),
        grouping={"max_height_mm": 3, "width_mm": .84, "gap_mm": .4, "span_mm": 5},
    )
    assert mesh.bounds[1, 2] == pytest.approx(.4)
    assert records[0].get("group_id") == records[1].get("group_id") is not None
    for record in records:
        assert record["height_control"]["effective_tops_mm"] == pytest.approx([.4])

def test_local_automation_runs_real_desktop_worker(desktop_window, tmp_path, monkeypatch):
    from pathlib import Path

    from memorymap_pipeline.desktop.automation import run

    monkeypatch.setattr(type(desktop_window.preview_view), 'load', lambda *_args: None, raising=False)

    route_path = Path('tests/fixtures/frame_route.gpx').resolve()
    project = DesktopProject(
        MapFrame(29.76, -95.37, 1000, 1400, 190, 240),
        gpx_path=str(route_path), include_roads=False, include_buildings=False,
        flat_border_enabled=True, route_layer_height_mm=.12,
    )
    project.save(tmp_path / 'project.json')
    request = tmp_path / 'job.json'
    request.write_text(json.dumps({'version': 1, 'project': 'project.json',
                                   'job_directory': 'output'}))
    assert run(request) == 0
    status = json.loads((tmp_path / 'output/status.json').read_text())
    assert status['state'] == 'complete'
    assert status['layer_states']['buildings'] == 'disabled'
    assert status['layer_states']['roads'] == 'disabled'
    from hashlib import sha256
    assert sha256((tmp_path / 'output/map.3mf').read_bytes()).hexdigest() == status['model_sha256']
    restored = DesktopProject.load(tmp_path / 'output/effective.trace.json')
    assert restored.flat_border_enabled
    assert restored.route_layer_height_mm == .12

def test_local_automation_failure_does_not_publish_result(desktop_window, tmp_path, monkeypatch):
    from pathlib import Path

    from memorymap_pipeline import generation
    from memorymap_pipeline.desktop.automation import run

    def fail(*_args, **_kwargs):
        raise generation.LayerGenerationError('roads', 'test network unavailable')

    monkeypatch.setattr(generation, 'generate_memory_map', fail)
    project = DesktopProject(
        MapFrame(29.76, -95.37, 1000, 1400, 190, 240),
        gpx_path=str(Path('tests/fixtures/frame_route.gpx').resolve()),
        include_roads=True, include_buildings=False,
    )
    project.save(tmp_path / 'project.json')
    request = tmp_path / 'job.json'
    request.write_text(json.dumps({'version': 1, 'project': 'project.json',
                                   'job_directory': 'output'}))
    assert run(request) == 1
    status = json.loads((tmp_path / 'output/status.json').read_text())
    assert status['state'] == 'failed'
    assert 'roads: failed' in status['error']
    assert not (tmp_path / 'output/map.3mf').exists()
    assert not (tmp_path / 'output/map.audit.json').exists()

def test_automation_load_opens_project_without_generating(desktop_window, tmp_path, monkeypatch):
    from pathlib import Path

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from memorymap_pipeline import generation
    from memorymap_pipeline.desktop.automation import run

    monkeypatch.setattr(generation, 'generate_memory_map',
                        lambda *_args, **_kwargs: pytest.fail('load must not generate'))
    project = DesktopProject(
        MapFrame(29.76, -95.37, 1000, 1400, 190, 240),
        gpx_path=str(Path('tests/fixtures/frame_route.gpx').resolve()),
        include_roads=True, include_buildings=False, map_style='street_grid',
        road_class_widths_mm={'motorways': 1.2, 'main': .8, 'local': .4, 'service': .4},
    )
    project.save(tmp_path / 'project.json')
    request = tmp_path / 'job.json'
    request.write_text(json.dumps({'version': 1, 'action': 'load', 'project': 'project.json',
                                   'job_directory': 'output'}))
    observed = []

    def inspect_and_exit():
        observed.append(json.loads((tmp_path / 'output/status.json').read_text()))
        QApplication.instance().quit()

    QTimer.singleShot(50, inspect_and_exit)
    assert run(request) == 0
    assert observed[0]['state'] == 'ready'
    assert observed[0]['map_style'] == 'street_grid'
    assert observed[0]['settings']['road_class_widths_mm']['local'] == .4
    assert observed[0]['route_point_count'] > 0
    assert json.loads((tmp_path / 'output/status.json').read_text())['state'] == 'closed'
    assert not (tmp_path / 'output/map.3mf').exists()
