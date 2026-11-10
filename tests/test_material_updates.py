import json
import re
import xml.etree.ElementTree as ET
import zipfile
from hashlib import sha256

import pytest
from shapely.geometry import box

from memorymap_pipeline.desktop.project import copy_generation_result
from memorymap_pipeline.mesh import build_base_plate, export_3mf, route_mesh_from_polygon


def generated_model(tmp_path):
    source = tmp_path / "generated.3mf"
    export_3mf(
        source,
        build_base_plate(40, 30, 1.6),
        route_mesh_from_polygon(box(3, 3, 35, 4), 2.2, -0.2),
        buildings_mesh=route_mesh_from_polygon(box(5, 12, 15, 20), 3.2, -0.2),
        start_marker_mesh=route_mesh_from_polygon(box(3, 5, 5, 7), 1.2, -0.2),
        road_class_meshes={"main": route_mesh_from_polygon(box(3, 8, 35, 9), 1, -0.2)},
    )
    audit = {
        "model_sha256": sha256(source.read_bytes()).hexdigest(),
        "settings": {"style_profile": "urban", "route_width_mm": 1.6},
        "statistics": {"route_height_mm": 2.0},
        "frame": {"width_mm": 40},
    }
    source.with_suffix(".audit.json").write_text(json.dumps(audit))
    return source


def model_xml(path):
    with zipfile.ZipFile(path) as archive:
        return archive.read(next(n for n in archive.namelist() if n.endswith(".model")))


def test_material_only_save_preserves_geometry_and_original_audit(tmp_path):
    source = generated_model(tmp_path)
    original, original_audit = source.read_bytes(), source.with_suffix(".audit.json").read_bytes()
    destination = tmp_path / "recolored.3mf"
    copy_generation_result(
        source,
        destination,
        layer_colors={"route": "#123456", "roads": "#445566"},
        color_settings={"finish": "Nocturne", "route_height_mm": 99},
    )
    strip = lambda text: re.sub(rb"<basematerials\b.*?</basematerials>", b"", text, flags=re.DOTALL)
    assert strip(model_xml(source)) == strip(model_xml(destination))
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(destination) as b:
        assert a.namelist() == b.namelist()
        for name in a.namelist():
            if not name.endswith(".model"):
                assert a.read(name) == b.read(name)
    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    doc = ET.fromstring(model_xml(destination))
    colors = {n.get("name"): n.get("displaycolor") for n in doc.findall(".//m:base", ns)}
    assert colors["Route"] == colors["Start Marker"] == "#123456FF"
    assert colors["Main Roads"] == "#445566FF"
    audit = json.loads(destination.with_suffix(".audit.json").read_text())
    assert audit["model_sha256"] == sha256(destination.read_bytes()).hexdigest()
    assert audit["material_update"]["source_model_sha256"] == sha256(original).hexdigest()
    assert audit["statistics"]["route_height_mm"] == 2.0
    assert audit["settings"]["route_width_mm"] == 1.6
    assert "route_height_mm" not in audit["settings"]
    assert source.read_bytes() == original
    assert source.with_suffix(".audit.json").read_bytes() == original_audit


@pytest.mark.parametrize("problem", ["invalid_color", "tampered_model", "in_place"])
def test_failed_recolor_preserves_existing_files(tmp_path, problem):
    source = generated_model(tmp_path)
    destination = tmp_path / "saved.3mf"
    destination.write_bytes(b"previous saved model")
    destination.with_suffix(".audit.json").write_bytes(b"previous audit")
    colors = {"route": "#123456"}
    if problem == "invalid_color":
        colors["route"] = "invalid"
    elif problem == "tampered_model":
        source.write_bytes(source.read_bytes() + b"tampered")
    elif problem == "in_place":
        destination = source
    old_model, old_report = (
        destination.read_bytes(),
        destination.with_suffix(".audit.json").read_bytes(),
    )
    with pytest.raises(ValueError):
        copy_generation_result(source, destination, layer_colors=colors)
    assert destination.read_bytes() == old_model
    assert destination.with_suffix(".audit.json").read_bytes() == old_report
