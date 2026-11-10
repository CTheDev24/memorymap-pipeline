"""Native layout checks; WebEngine is exercised by the offline smoke test."""

from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtWidgets import QApplication, QWidget

from memorymap_pipeline.desktop import window as desktop
from memorymap_pipeline.desktop.project import DesktopProject
from memorymap_pipeline.desktop.studio_ui import SettingsSection
from memorymap_pipeline.gpx_loader import load_route_from_gpx
from memorymap_pipeline.map_frame import MapFrame


class WebPage(QObject):
    def __init__(self, scripts, parent):
        super().__init__(parent)
        self.scripts = scripts

    def setWebChannel(self, channel):
        pass

    def runJavaScript(self, script):
        self.scripts.append(script)


class WebView(QWidget):
    loadFinished = Signal(bool)

    def __init__(self):
        super().__init__()
        self.scripts = []
        self._page = WebPage(self.scripts, self)

    def page(self):
        return self._page

    def settings(self):
        return SimpleNamespace(setAttribute=lambda *args: None)

    def setHtml(self, *args):
        pass

    def load(self, *args):
        pass


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["Studio UI tests", "-platform", "offscreen"])


@pytest.fixture
def studio(monkeypatch, tmp_path, application):
    app = application
    preferences = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(desktop, "QSettings", lambda *args: preferences)
    monkeypatch.setattr(desktop, "QWebEngineView", WebView)
    window = desktop.MemoryMapWindow()
    window.show()
    app.processEvents()
    yield window, app, preferences
    window.close()
    window.deleteLater()
    app.processEvents()


def load_fixture(window):
    path = Path(__file__).parent / "fixtures" / "frame_route.gpx"
    route = load_route_from_gpx(path)
    frame = MapFrame.fit_route(route.points, 240, 190, 0)
    window._apply_project(DesktopProject(frame=frame, gpx_path=str(path), map_style="cityscape"),
                          path, route)


def test_disclosures_and_theme_preserve_project_and_generation(studio):
    window, app, preferences = studio
    load_fixture(window)
    before = asdict(window._project_state())
    revision = window._height_revision
    assert window.generate.isEnabled()
    assert not window.logo.pixmap().isNull()
    for section in window.findChildren(SettingsSection):
        was_enabled = section.content.isEnabled()
        section.header.click()
        section.header.click()
        assert section.content.isEnabled() == was_enabled
    window.theme_toggle.click()
    app.processEvents()
    assert preferences.value("appearance/dark", type=bool)
    assert window.map_view.scripts[-1].endswith('("dark");')
    assert window.preview_view.scripts[-1].endswith('("dark");')
    assert asdict(window._project_state()) == before
    assert window._height_revision == revision
    assert window.generate.isEnabled()
    window.theme_toggle.click()
    assert not preferences.value("appearance/dark", type=bool)


def test_style_switches_preserve_section_visibility_when_collapsed(studio):
    window, app, _ = studio
    for style in ("terrain", "street_grid", "cityscape"):
        window.map_style.setCurrentIndex(window.map_style.findData(style))
        app.processEvents()
        assert window.building_box.isVisible() == (style == "cityscape")
        assert window.terrain_box.isVisible() == (style == "terrain")
        assert window.road_width_box.isVisible() == (style != "terrain")
        assert not window.building_box.header.isChecked()
    window.building_box.header.click()
    window.advanced_heights.click()
    assert window.height_box.isVisible()


def test_dark_preference_restores_and_switching_does_not_enable_busy_actions(studio):
    window, app, _ = studio
    window.generate.setEnabled(False)
    window.save.setEnabled(False)
    window.height_box.setEnabled(False)
    window.theme_toggle.click()
    assert not window.generate.isEnabled()
    assert not window.save.isEnabled()
    assert not window.height_box.isEnabled()
    restored = desktop.MemoryMapWindow()
    assert restored.theme_toggle.isChecked()
    restored.close()
    restored.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("width,height", [(1100, 700), (1450, 810)])
def test_generate_stays_visible_while_scrolling_and_showing_warnings(studio, width, height):
    window, app, _ = studio
    window.resize(width, height)
    for section in window.findChildren(SettingsSection):
        section.header.setChecked(True)
    window.add_warning("Fixture warning")
    app.processEvents()
    assert window.warnings.isVisible()
    assert window.activity_toggle.isChecked()
    assert "Fixture warning" in window.warnings.toPlainText()
    scroll = window.controls_scroll.verticalScrollBar()
    assert scroll.maximum() > 0
    before = window.generate.mapTo(window, window.generate.rect().topLeft())
    scroll.setValue(scroll.maximum())
    app.processEvents()
    assert window.generate.mapTo(window, window.generate.rect().topLeft()) == before
    for control in (window.generate, window.rebuild, window.save, window.theme_toggle):
        assert control.isVisible()
        top_left = control.mapTo(window, control.rect().topLeft())
        bottom_right = control.mapTo(window, control.rect().bottomRight())
        assert window.rect().contains(top_left)
        assert window.rect().contains(bottom_right)
    window.activity_toggle.click()
    assert window.warnings.isHidden()
