"""Capture the real Qt shell in both themes without changing user preferences.

Usage: python tools/verify_studio_ui.py build/studio-ui [--online]
The default run blocks remote map requests; --online uses the existing basemap.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineUrlRequestInterceptor
from PySide6.QtWidgets import QApplication

from memorymap_pipeline.desktop import window as desktop
from memorymap_pipeline.desktop.studio_ui import SettingsSection

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("output", type=Path)
parser.add_argument("--online", action="store_true")
args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=True)
app = QApplication([])


class Offline(QWebEngineUrlRequestInterceptor):
    def interceptRequest(self, info):
        if info.requestUrl().scheme() in {"http", "https"}:
            info.block(True)


if not args.online:
    interceptor = Offline(app)
    QWebEngineProfile.defaultProfile().setUrlRequestInterceptor(interceptor)

preferences = QSettings(str((args.output / "capture.ini").resolve()), QSettings.Format.IniFormat)
preferences.setValue("appearance/dark", False)
desktop.QSettings = lambda *unused: preferences
window = desktop.MemoryMapWindow()
window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
# Match the selected mock's physical viewport at the display's actual scale.
scale = window.devicePixelRatioF()
window.resize(round(1710 / scale), round(920 / scale))
window.show()
states = iter(("light", "dark", "dark-expanded", "light-minimum", "terrain", "street_grid"))
report = {"passed": False, "captures": [], "online_basemap": args.online}


def capture_next():
    state = next(states, None)
    if state is None:
        report["passed"] = True
        (args.output / "ui-checks.json").write_text(json.dumps(report, indent=2))
        window.close()
        app.exit(0)
        return
    window.theme_toggle.setChecked(state.startswith("dark"))
    if state in {"terrain", "street_grid"}:
        window.map_style.setCurrentIndex(window.map_style.findData(state))
    if state == "dark-expanded":
        for section in window.findChildren(SettingsSection):
            section.header.setChecked(True)
        window.add_warning("Example warning — review generation details before printing.")
    if state == "light-minimum":
        window.resize(1100, 700)

    def capture():
        try:
            assert window.generate.isVisible()
            for control in (window.generate, window.save, window.rebuild, window.theme_toggle):
                assert window.rect().contains(control.mapTo(window, control.rect().bottomRight()))
            if state == "dark-expanded":
                window.controls_scroll.verticalScrollBar().setValue(
                    window.controls_scroll.verticalScrollBar().maximum()
                )
                app.processEvents()
            assert window.grab().save(str(args.output / f"{state}.png"))
            report["captures"].append(state)
            print("captured", state, flush=True)
            capture_next()
        except Exception as error:  # noqa: BLE001 - persist native UI failures before exiting.
            report["error"] = repr(error)
            (args.output / "ui-checks.json").write_text(json.dumps(report, indent=2))
            app.exit(1)

    QTimer.singleShot(600, capture)


QTimer.singleShot(6000 if args.online else 800, capture_next)
QTimer.singleShot(20000, lambda: app.exit(1))
sys.exit(app.exec())
