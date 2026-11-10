"""Offline packaged-app smoke test: real Qt, generation, export and WebEngine."""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path


def run(report_path: str) -> int:
    destination = Path(report_path).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    work = destination.parent / (destination.stem + "-files")
    work.mkdir(exist_ok=True)
    report = {"passed": False, "stage": "TLS initialization", "frozen": bool(getattr(sys, "frozen", False))}

    def record(**values):
        report.update(values)
        destination.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Only this explicit smoke mode changes platform/cache settings. No network
    # requests or user map files are needed for the synthetic generation.
    os.environ["QT_QPA_PLATFORM"] = "windows" if sys.platform == "win32" else "offscreen"
    os.environ["LOCALAPPDATA"] = str(work / "appdata")
    os.environ["MPLCONFIGDIR"] = str(work / "mpl-cache")
    record()
    try:
        record(tls=_check_tls(), stage="Qt import")
        from PySide6.QtCore import Qt, QTimer, qVersion
        from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineUrlRequestInterceptor
        from PySide6.QtWidgets import QApplication

        from .window import MemoryMapWindow

        app = QApplication.instance() or QApplication(["Trace Studio smoke test"])
        record(stage="window creation", qt_version=qVersion())
        if sys.platform == "win32":
            import ctypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetModuleHandleW.restype = ctypes.c_void_p
            kernel.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
            buffer = ctypes.create_unicode_buffer(32768)
            kernel.GetModuleFileNameW(kernel.GetModuleHandleW("icuuc.dll"), buffer, len(buffer))
            record(loaded_icuuc=buffer.value)

        class OfflineOnly(QWebEngineUrlRequestInterceptor):
            def interceptRequest(self, info):
                if info.requestUrl().scheme() in {"http", "https"}:
                    info.block(True)

        interceptor = OfflineOnly(app)
        QWebEngineProfile.defaultProfile().setUrlRequestInterceptor(interceptor)
        window = MemoryMapWindow()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        window.show()
        record(stage="offline generation", window_created=True)
        model, preview, updates = _generate_fixture(work)
        record(stage="WebEngine preview", model_exported=str(model), preview_exported=str(preview),
               layer_updates=updates)
        window.preview_view.loadFinished.connect(
            lambda ok: record(page_load_ok=ok, page_url=window.preview_view.url().toString())
        )
        window.preview_view.page().renderProcessTerminated.connect(
            lambda status, code: record(renderer_exit_status=str(status), renderer_exit_code=code)
        )
        window._generation_height_revision = window._height_revision
        window.set_result(str(model), str(preview))
        window.route_width.setValue(window.route_width.value() + 0.1)
        if not window.save.isEnabled() or window.result_path != model:
            raise ValueError("Draft settings discarded the generated model or disabled Save")
        record(draft_settings_preserve_result=True)
        color_revision = window._height_revision
        window.route_accent.setCurrentIndex(window.route_accent.findData("Volt Lime"))
        if window._height_revision != color_revision:
            raise ValueError("Color editing incorrectly invalidated geometry")
        from .project import copy_generation_result

        colored_model = work / "live-colors.3mf"
        copy_generation_result(model, colored_model, layer_colors=dict(window.layer_colors))
        colored_audit = json.loads(colored_model.with_suffix(".audit.json").read_text())
        if colored_audit["settings"]["layer_colors"]["route"] != "#C7FF00":
            raise ValueError("Live color was not saved without regeneration")
        record(live_colors_without_regeneration=True)
        timer = QTimer(app)
        timer.setInterval(250)

        def inspect(value):
            if not value or report.get("passed"):
                return
            data = json.loads(value)
            record(last_webengine_state=data)
            if data.get("ready"):
                record(passed=True, stage="complete", preview=data)
                app.exit(0)
            elif data.get("error"):
                record(stage="preview failed", error=data["status"])
                app.exit(1)

        def poll():
            window.preview_view.page().runJavaScript(
                "JSON.stringify({ready: !!document.getElementById('status')?.hidden, "
                "error: !!document.getElementById('status')?.classList.contains('error'), "
                "status: document.getElementById('status')?.textContent, "
                "info: document.getElementById('info')?.textContent, "
                "canvas: !!document.querySelector('canvas'), url: location.href, title: document.title})",
                inspect,
            )

        def timeout():
            if not report.get("passed"):
                record(stage="preview timed out", error="Preview did not load within 30 seconds")
                app.exit(1)

        timer.timeout.connect(poll)
        timer.start()
        QTimer.singleShot(30000, timeout)
        app.exec()
        timer.stop()
        window.close()
        return 0 if report["passed"] else 1
    except Exception:  # noqa: BLE001 - emit frozen startup errors to the report, not a dialog.
        record(error=traceback.format_exc())
        return 1


def _check_tls() -> dict:
    """Exercise the requests TLS setup without depending on an online server."""
    import ssl

    import certifi

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=certifi.where())
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise ValueError("Packaged TLS certificate and hostname verification must remain enabled")
    return {"initialized": True, "certificate_verification": True, "hostname_verification": True}


def _generate_fixture(work: Path) -> tuple[Path, Path, dict]:
    from dataclasses import replace

    import numpy as np

    from ..generation import GenerationRequest, generate_memory_map
    from ..generation_cache import GenerationCache
    from ..gpx_loader import Route, RoutePoint
    from ..map_frame import MapFrame
    from .preview import export_preview_glb

    frame = MapFrame(29.76, -95.37, 1000, 1000, 100, 100)
    lat, lon = frame.print_to_lonlat(np.array([20, 80]), np.array([20, 20]))
    route = Route([RoutePoint(float(a), float(b)) for a, b in zip(lat, lon)])
    lat, lon = frame.print_to_lonlat(np.array([40, 60, 60, 40, 40]), np.array([40, 40, 60, 60, 40]))
    source = work / "building.geojson"
    source.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"building": "yes", "height": 10},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [list(zip(lon.tolist(), lat.tolist()))],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    request = GenerationRequest(
            route=route,
            frame=frame,
            output_path=work / "smoke.3mf",
            include_roads=False,
            buildings_file=source,
            config={"building_height_mode": "proportional", "building_height_multiplier": 2},
    )
    cache = GenerationCache()
    result = generate_memory_map(request, cache=cache)
    if result.buildings_mesh is None or abs(result.buildings_mesh.bounds[1, 2] - 2) > 1e-6:
        raise ValueError("Packaged proportional-height generation produced the wrong roof height")
    taller_request = replace(request, route_height_mm=5.0, output_path=work / "route-update.3mf")
    taller = generate_memory_map(taller_request, cache=cache)
    if cache.built != ["route"] or abs(taller.route_mesh.bounds[1, 2] - 5.0) > 1e-6:
        raise ValueError("Packaged route-height update rebuilt unrelated layers or lost its height")
    for name in ("base", "buildings"):
        if not np.array_equal(result.meshes[name].vertices, taller.meshes[name].vertices):
            raise ValueError("Route-height update changed an unrelated mesh")
    recolored = generate_memory_map(
        replace(taller_request, output_path=work / "color-update.3mf",
                config={**taller_request.config, "layer_colors": {"route": "#123456"}}),
        cache=cache,
    )
    if cache.built or recolored.route_mesh.visual.face_colors[0, :3].tolist() != [18, 52, 86]:
        raise ValueError("Packaged color update rebuilt geometry or lost its color")
    updates = {"route_height_only": True, "colors_without_geometry": True}
    empty_roads = work / "roads.geojson"
    empty_roads.write_text(json.dumps({"type": "FeatureCollection", "features": []}))
    city = generate_memory_map(
        GenerationRequest(
            route=route,
            frame=frame,
            output_path=work / "city-relief-smoke.3mf",
            roads_file=empty_roads,
            include_roads=False,
            buildings_file=source,
            water_polygons=[],
            open_space_polygons=[],
            config={"building_appearance_mode": "city_relief"},
        )
    )
    if city.buildings_mesh is None or city.stats["layer_states"]["buildings"] != "complete":
        raise ValueError("Packaged City relief generation lost the building layer")
    if not city.buildings_mesh.is_watertight or not city.buildings_mesh.is_winding_consistent:
        raise ValueError("Packaged City relief building mesh failed closure checks")
    preview = work / "smoke.glb"
    export_preview_glb(result.meshes, preview)
    return result.output_path, preview, updates
