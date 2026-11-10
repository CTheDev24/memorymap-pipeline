"""Qt worker for running the in-process generation service off the UI thread."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot


class GenerationWorker(QObject):
    progress = Signal(int, str)
    warning = Signal(str)
    completed = Signal(str, str)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, request_data: dict, cache=None) -> None:
        super().__init__()
        self.request_data = request_data
        self.cache = cache

    @Slot()
    def run(self) -> None:
        try:
            from ..generation import GenerationRequest, generate_memory_map

            request = GenerationRequest(**self.request_data)
            result = generate_memory_map(
                request, progress_callback=self._progress,
                **({"cache": self.cache} if self.cache is not None else {}),
            )
            stats = getattr(result, "stats", {})
            states = stats.get("layer_states", {})
            buildings = stats.get("building_generalization", {}) or {}
            self.progress.emit(
                100,
                "Layers: "
                + ", ".join(f"{k}: {v}" for k, v in states.items())
                + f"; buildings: {buildings.get('source_building_count', 0)} source, {buildings.get('represented_source_count', 0)} represented, {buildings.get('omitted_count', 0)} omitted, {buildings.get('unresolved_count', 0)} unresolved",
            )
            for warning in result.warnings:
                self.warning.emit(str(warning))
            preview_path = Path(result.output_path).with_name("memorymap-preview.glb")
            preview_value = ""
            try:
                from .preview import export_preview_glb

                export_preview_glb(result.meshes, preview_path)
                preview_value = str(preview_path)
            except Exception as exc:  # preview failure must not discard a valid 3MF
                self.warning.emit(
                    f"3D preview unavailable; the 3MF was generated successfully: {exc}"
                )
            self.completed.emit(str(result.output_path), preview_value)
        except Exception as exc:  # worker boundary: surface all pipeline failures
            states = getattr(exc, "layer_states", {})
            state_text = "; ".join(f"{layer}: {state}" for layer, state in states.items())
            self.failed.emit((state_text + ". " if state_text else "") + str(exc))
        finally:
            self.finished.emit()

    def _progress(self, value: int | float, message: str = "") -> None:
        self.progress.emit(max(0, min(100, int(value))), str(message))


__all__ = ["GenerationWorker"]
