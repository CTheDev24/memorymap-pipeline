"""Update generated 3MF material colors without touching serialized geometry."""

from __future__ import annotations

import json
import os
import re
import zipfile
from hashlib import sha256
from html import unescape
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from ..map_styles import ROAD_CLASS_NAMES
from ..palettes import resolve_palette

_TABLE = re.compile(r"<(?P<tag>(?:[\w.-]+:)?basematerials)\b[^>]*>.*?</(?P=tag)>", re.DOTALL)
_BASE = re.compile(r"<(?:[\w.-]+:)?base\b[^>]*>")
_LAYERS = {
    "Base": "base",
    "Route": "route",
    "Start Marker": "route",
    "Finish Marker": "route",
    "Roads": "roads",
    "Buildings": "buildings",
    "Water": "water",
    "Landscape": "landscape",
    **dict.fromkeys(ROAD_CLASS_NAMES.values(), "roads"),
}


def recolor_generation_result(
    source: Path, destination: Path, colors: dict, color_preset=None, color_settings=None
) -> None:
    """Save a material-only derivative with its own hash-bound audit.

    The original result remains immutable. All ZIP entries and model XML outside
    the base-material tables are preserved byte-for-byte, including geometry,
    assembly transforms, part identities, and material assignments.
    """
    if source.resolve() == destination.resolve():
        raise ValueError("Choose a different filename to save changed colors")
    original = source.read_bytes()
    audit = json.loads(source.with_suffix(".audit.json").read_text(encoding="utf-8"))
    source_hash = sha256(original).hexdigest()
    if audit.get("model_sha256") != source_hash:
        raise ValueError("The generated model does not match its audit")
    settings = audit["settings"]
    palette = resolve_palette(
        settings.get("style_profile", "urban"),
        color_preset or settings.get("color_preset"),
        {**settings.get("layer_colors", {}), **colors},
    )
    material_count = 0

    def material(match):
        nonlocal material_count
        tag = match.group()
        name = re.search(r'\bname="([^"]+)"', tag)
        if name is None or unescape(name[1]) not in _LAYERS:
            raise ValueError("Generated model contains an unsupported material")
        if not re.search(r'\bdisplaycolor="[^"]*"', tag):
            raise ValueError("Generated material has no display color")
        material_count += 1
        if _LAYERS[unescape(name[1])] not in colors:
            return tag
        color = palette[_LAYERS[unescape(name[1])]] + "FF"
        return re.sub(r'\bdisplaycolor="[^"]*"', f'displaycolor="{color}"', tag, count=1)

    # Prepare and validate both outputs before replacing any chosen destination.
    with TemporaryDirectory(prefix="trace-colors-", dir=destination.parent) as temporary:
        model = Path(temporary) / "model.3mf"
        with zipfile.ZipFile(BytesIO(original)) as archive, zipfile.ZipFile(model, "w") as output:
            output.comment = archive.comment
            for entry in archive.infolist():
                data = archive.read(entry.filename)
                if entry.filename.lower().endswith(".model"):
                    text = data.decode("utf-8")
                    data = _TABLE.sub(lambda m: _BASE.sub(material, m.group()), text).encode(
                        "utf-8"
                    )
                output.writestr(entry, data)
        if material_count == 0:
            raise ValueError("Generated model has no named base materials")
        settings["layer_colors"] = palette
        if color_preset is not None:
            settings["color_preset"] = color_preset
        for key, value in (color_settings or {}).items():
            if key in {"finish", "route_accent", "custom_route_color"}:
                settings[key] = value
        # A finish color applies to every road class, matching the live preview.
        if "roads" in colors:
            settings["road_class_colors"] = {}
        audit["model_sha256"] = sha256(model.read_bytes()).hexdigest()
        audit["material_update"] = {
            "algorithm": "materials-only-v1",
            "source_model_sha256": source_hash,
            "geometry_unchanged": True,
        }
        from ..build_identity import build_identity

        audit["material_update"]["build"] = build_identity()
        report = Path(temporary) / "model.audit.json"
        report.write_text(json.dumps(audit, indent=2, allow_nan=False), encoding="utf-8")
        os.replace(model, destination)
        os.replace(report, destination.with_suffix(".audit.json"))
