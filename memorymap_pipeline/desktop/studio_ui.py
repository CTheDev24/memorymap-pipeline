"""Presentation-only widgets and themes for the native Trace Studio shell."""

from pathlib import Path
from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QGroupBox, QToolButton, QVBoxLayout, QWidget


class SettingsSection(QGroupBox):
    """A disclosure that hides its contents without changing their enabled state.

    Keeping the section itself as the group preserves the existing style-specific
    visibility and enablement rules in the desktop window.
    """

    def __init__(self, title: str) -> None:
        super().__init__()
        self._section_title = title
        self.header = None

    def title(self) -> str:
        return self._section_title

    def setTitle(self, title: str) -> None:
        self._section_title = title
        if self.header is not None:
            self.header.setText(title.replace("&", "&&"))

    def make_collapsible(self, expanded: bool = False) -> None:
        self.content = QWidget()
        # Qt reparents the existing layout, including all original controls.
        self.content.setLayout(self.layout())
        self.content.layout().setContentsMargins(4, 4, 4, 8)
        self.header = QToolButton()
        self.header.setObjectName("sectionHeader")
        self.header.setText(self._section_title.replace("&", "&&"))
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setCheckable(True)
        self.header.setSizePolicy(
            self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy()
        )
        self.header.setAccessibleName(self._section_title)
        self.header.toggled.connect(self.set_expanded)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.header)
        layout.addWidget(self.content)
        self.header.setChecked(expanded)
        self.set_expanded(expanded)

    def set_expanded(self, expanded: bool) -> None:
        self.content.setVisible(expanded)
        self.header.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )


def apply_theme(window, dark: bool) -> None:
    """Apply a scoped palette, including native popups and disabled controls."""
    QApplication.instance().setStyle("Fusion")
    colors = (
        {"bg": "#202326", "surface": "#272b2e", "field": "#303538", "text": "#f0efeb",
         "muted": "#b3b6b5", "border": "#454b4d", "hover": "#393f42", "accent": "#ff936e",
         "selected": "#543b32", "disabled": "#858a8b"}
        if dark else
        {"bg": "#f7f4ef", "surface": "#fcfaf7", "field": "#ffffff", "text": "#292c2d",
         "muted": "#656b6d", "border": "#d8d4cd", "hover": "#eee9e1", "accent": "#b64220",
         "selected": "#fbe0d2", "disabled": "#858787"}
    )
    assets = Path(__file__).parent / "assets"
    theme = "dark" if dark else "light"
    for direction in ("up", "down"):
        colors[f"arrow_{direction}"] = (assets / f"spin-{direction}-{theme}.png").as_posix()
    palette = QPalette()
    for role, key in (
        (QPalette.ColorRole.Window, "bg"), (QPalette.ColorRole.WindowText, "text"),
        (QPalette.ColorRole.Base, "field"), (QPalette.ColorRole.AlternateBase, "surface"),
        (QPalette.ColorRole.Text, "text"), (QPalette.ColorRole.Button, "surface"),
        (QPalette.ColorRole.ButtonText, "text"), (QPalette.ColorRole.ToolTipBase, "field"),
        (QPalette.ColorRole.ToolTipText, "text"), (QPalette.ColorRole.Highlight, "accent"),
        (QPalette.ColorRole.HighlightedText, "field"),
    ):
        palette.setColor(role, QColor(colors[key]))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText,
                 QPalette.ColorRole.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors["disabled"]))
    window.setPalette(palette)
    window.setStyleSheet(Template("""
        QWidget { font-family: 'Segoe UI'; font-size: 14px;
            background: ${bg}; color: ${text}; }
        QMainWindow, QWidget#studioRoot { background: ${bg}; color: ${text}; }
        QWidget#studioHeader, QWidget#studioFooter { background: ${surface}; }
        QLabel { color: ${text}; background: transparent; }
        QLabel#wordmark { font-size: 18px; font-weight: 600; letter-spacing: 2px; }
        QLabel#projectName, QLabel#statusText { color: ${muted}; }
        QPushButton, QToolButton { color: ${text}; background: ${surface};
            border: 1px solid ${border}; border-radius: 6px; padding: 8px 12px; }
        QPushButton:hover, QToolButton:hover { background: ${hover}; }
        QPushButton:focus, QToolButton:focus, QComboBox:focus, QDoubleSpinBox:focus {
            border: 1px solid ${accent}; }
        QPushButton:checked { background: ${selected}; color: ${accent}; }
        QPushButton:disabled { color: ${disabled}; background: ${bg}; }
        QPushButton#generateButton { background: #c84924; color: white;
            border: 1px solid #c84924; font-weight: 600; padding: 11px 24px; }
        QPushButton#generateButton:hover { background: #b43f1e; }
        QPushButton#generateButton:disabled { background: ${border};
            color: ${muted}; border-color: ${border}; }
        QGroupBox { border: 0; border-top: 1px solid ${border};
            margin-top: 8px; padding-top: 8px; color: ${text}; }
        QGroupBox::title { subcontrol-origin: margin; left: 0; padding: 0 4px; }
        QGroupBox#mapStyleSelector { border: 0; margin: 0; padding: 0; }
        QLabel#settingsTitle { font-weight: 600; padding-bottom: 6px; }
        QToolButton#sectionHeader { border: 0; background: transparent;
            text-align: left; font-weight: 600; padding: 8px 2px; }
        QToolButton#sectionHeader:hover { background: ${hover}; }
        QComboBox, QDoubleSpinBox, QTextEdit { background: ${field}; color: ${text};
            border: 1px solid ${border}; border-radius: 5px; padding: 6px; }
        QComboBox:disabled, QDoubleSpinBox:disabled { color: ${disabled}; }
        QDoubleSpinBox { padding-right: 22px; }
        QDoubleSpinBox::up-button { subcontrol-origin: border;
            subcontrol-position: top right; width: 20px; border: 0; background: transparent; }
        QDoubleSpinBox::down-button { subcontrol-origin: border;
            subcontrol-position: bottom right; width: 20px; border: 0; background: transparent; }
        QDoubleSpinBox::up-arrow { image: url("${arrow_up}"); width: 10px; height: 10px; }
        QDoubleSpinBox::down-arrow { image: url("${arrow_down}"); width: 10px; height: 10px; }
        QComboBox QAbstractItemView { background: ${field}; color: ${text};
            selection-background-color: ${selected}; selection-color: ${text}; }
        QCheckBox, QRadioButton { color: ${text}; spacing: 7px; padding: 3px 0; }
        QCheckBox:disabled, QRadioButton:disabled { color: ${disabled}; }
        QScrollArea { border: 0; background: ${bg}; }
        QScrollBar:vertical { background: ${bg}; width: 10px; margin: 0; }
        QScrollBar::handle:vertical { background: ${border}; min-height: 36px; border-radius: 4px; }
        QScrollBar::handle:vertical:hover { background: ${muted}; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
        QTabWidget::pane { border: 0; }
        QTabBar::tab { background: ${bg}; color: ${muted}; padding: 10px 23px;
            border-bottom: 2px solid transparent; }
        QTabBar::tab:selected { color: ${accent}; background: ${selected};
            border-bottom: 2px solid ${accent}; }
        QSplitter::handle { background: ${border}; width: 1px; }
        QProgressBar { background: ${hover}; color: ${text};
            border: 0; border-radius: 4px; text-align: center; min-height: 8px; }
        QProgressBar::chunk { background: #d46b42; border-radius: 4px; }
        QMenuBar, QMenu { background: ${surface}; color: ${text}; }
        QMenu::item:selected { background: ${selected}; }
        QToolTip { background: ${field}; color: ${text}; border: 1px solid ${border}; }
    """).substitute(colors))
