"""Bounded, session-local layer reuse with conservative dependency keys."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import fields, is_dataclass
from enum import Enum
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import numpy as np

COLORS = {
    "layer_colors",
    "color_preset",
    "road_class_colors",
    "finish",
    "route_accent",
    "custom_route_color",
}
BUILDING_HEIGHTS = {
    "building_height_mode",
    "building_height_multiplier",
    "building_height_min_mm",
    "building_height_max_mm",
    "max_print_height_mm",
    "min_building_height_mm",
    "building_default_height_m",
    "building_levels_to_m",
    "building_max_real_height_m",
    "building_vertical_exaggeration",
}
ROAD_DIMENSIONS = {
    "road_widths",
    "landscape_road_widths",
    "road_class_widths_mm",
    "road_height",
    "landscape_road_height",
    "street_spacing_mm",
}


def fingerprint(value):
    """Hash actual input content, including arrays and immutable geometries."""

    def encode(item):
        if isinstance(item, np.ndarray):
            return [str(item.dtype), item.shape, sha256(item.tobytes()).hexdigest()]
        if isinstance(item, np.generic):
            return item.item()
        if hasattr(item, "wkb"):
            return [item.geom_type, sha256(item.wkb).hexdigest()]
        if is_dataclass(item):
            return {f.name: encode(getattr(item, f.name)) for f in fields(item)}
        if isinstance(item, dict):
            return {
                str(k): encode(v) for k, v in sorted(item.items(), key=lambda pair: str(pair[0]))
            }
        if isinstance(item, (list, tuple)):
            return [encode(v) for v in item]
        if isinstance(item, (set, frozenset)):
            return sorted((encode(v) for v in item), key=repr)
        if isinstance(item, Enum):
            return encode(item.value)
        if isinstance(item, Path):
            return str(item.resolve())
        if item is None or isinstance(item, (str, bool, int, float)):
            return item
        # Unknown configuration objects must cause a miss, never unsafe reuse.
        return ["uncacheable", uuid4().hex]

    return sha256(json.dumps(encode(value), sort_keys=True).encode()).hexdigest()


def source_identity(path):
    if path is None:
        return None
    resolved = Path(path).resolve()
    return (
        str(resolved),
        sha256(resolved.read_bytes()).hexdigest() if resolved.is_file() else None,
    )


class GenerationCache:
    """One entry per stage; exports always receive independent working copies.

    A cache belongs to one desktop session and is only used by its serial worker.
    Failed stages are never committed. Unknown setting changes invalidate layers.
    """

    def __init__(self):
        self._entries = {}
        self.reused = []
        self.built = []

    def clear(self):
        self._entries.clear()

    def begin(self, request):
        self.reused = []
        self.built = []
        self._inputs = {
            f.name: (
                source_identity(getattr(request, f.name))
                if f.name.endswith("_file")
                else getattr(request, f.name)
            )
            for f in fields(request)
            if f.name not in {"output_path", "export_model", "building_diagnostics", "config"}
        }
        self._config = request.config

    def key(self, stage):
        ignored = set(COLORS)
        inputs = dict(self._inputs)
        if stage in {"surface", "route", "roads"}:
            ignored.update(BUILDING_HEIGHTS)
        if stage in {"surface", "route"}:
            ignored.update(ROAD_DIMENSIONS)
        if stage != "route":
            inputs.pop("route_height_mm", None)
        if stage == "surface":
            inputs.pop("route_width_mm", None)
        return fingerprint((inputs, {k: v for k, v in self._config.items() if k not in ignored}))

    def restore(self, stage, key, warnings=None, *, copy=True):
        entry = self._entries.get(stage)
        if entry is None or entry[0] != key:
            self.built.append(stage)
            return None
        self.reused.append(stage)
        if warnings is not None:
            warnings.extend(entry[2])
        return deepcopy(entry[1]) if copy else entry[1]

    def store(self, stage, key, value, warnings=(), *, copy=True):
        self._entries[stage] = (key, deepcopy(value) if copy else value, list(warnings))
