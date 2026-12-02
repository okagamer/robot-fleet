"""Optional Qt application bootstrap; imported only by an explicit GUI command."""

import logging
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLocale, Qt, QTimer, QTranslator
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from robot_fleet.gui.main_window import MainWindow

STYLE = """
QWidget { font-family: "Inter", "Noto Sans", "DejaVu Sans", sans-serif; font-size: 10pt; }
QMainWindow { background: #eaf0f5; }
QMenuBar { background: #f5f8fb; color: #31475d; padding: 1px 6px; }
QMenuBar::item { padding: 4px 8px; }
QMenuBar::item:selected { background: #e0eaf3; border-radius: 4px; }
QWidget#surface, QWidget#simulationControls {
    background: #ffffff; border: 1px solid #cfdde7; border-radius: 9px; }
QWidget#speedControl { background: #edf3f9; border-radius: 6px; }
QLabel#speedLabel { color: #3d5669; font-weight: bold; }
QLabel#mapDimensions { color: #425b71; background: #edf3f8; padding: 3px 7px; border-radius: 4px; }
QLabel#mapLegend { color: #364f62; background: #eff4f8; padding: 5px 8px; border-radius: 5px; }
QLabel#sectionTitle { font-size: 12pt; }
QLabel#selectionNote { background: #e7effb; color: #234a79; padding: 5px 8px; border-radius: 4px; }
QToolButton { color: #294b6b; background: white; border: 1px solid #bfced7; padding: 3px 8px;
              border-radius: 4px; }
QToolButton:checked { background: #dce9fa; }
QToolButton:hover { background: #ebf2fc; border-color: #7d9fc7; }
QLabel#muted { color: #546a78; }
QLabel#advisory { background: #fff2cf; color: #63410b; border-left: 4px solid #bd861d;
                  padding: 6px 10px; }
QLabel#headerCaption { color: #c5d9e8; font-size: 9pt; }
QLabel#headerValue { color: white; font-size: 15pt; font-weight: bold; }
QLabel#runState[state="BLOCKED"], QLabel#runState[state="ERROR"] {
    background: #ffe2ad; color: #5c390c; }
QLabel#runState[state="RUNNING"] { background: #d6e8ff; color: #193f7f; }
QLabel#runState[state="PAUSED"] { background: #e5eaf3; color: #3b4f67; }
QProgressBar#chargeGauge { background: #dae5eb; border: none; border-radius: 2px; }
QProgressBar#chargeGauge::chunk { background: #2563eb; border-radius: 2px; }
QLineEdit { padding: 4px 8px; background: white; border: 1px solid #adbec7; border-radius: 4px; }
QLineEdit:focus { border-color: #4074c1; }
QWidget#fleetHeader { background: #12293e; border-radius: 9px; }
QWidget#headerStat { background: #1d3a51; border: 1px solid #2b495e; border-radius: 6px; }
QLabel#fleetTitle { color: white; font-size: 19pt; font-weight: bold; }
QLabel#runState { color: #e3effb; background: #2c4a60; border-radius: 6px; padding: 5px 10px; }
QLabel#sectionTitle, QDockWidget::title { font-weight: bold; color: #1b374c; }
QDockWidget::title { background: #dce8f0; padding: 6px 12px; }
QPushButton, QComboBox { background: white; color: #243e59; border: 1px solid #aebfc6;
                         border-radius: 6px; padding: 5px 10px; }
QComboBox { padding-right: 20px; }
QPushButton:hover, QComboBox:hover { background: #edf4fc; border-color: #7798c1; }
QPushButton:pressed { background: #dce8f9; }
QPushButton#primaryButton:enabled, QPushButton#simulationStart:enabled {
    color: white; font-weight: bold; padding: 5px 17px; }
QPushButton#primaryButton:enabled { background: #2454a6; border-color: #2454a6; }
QPushButton#primaryButton:hover:enabled { background: #1d4488; }
QPushButton#primaryButton:pressed:enabled { background: #183a75; }
QPushButton#simulationStart:enabled { background: #087467; border-color: #087467; }
QPushButton#simulationStart:hover:enabled { background: #075f55; }
QPushButton#simulationStart:pressed:enabled { background: #064e46; }
QPushButton#reportButton:enabled, QPushButton#secondaryAction:enabled {
    color: #214988; background: #eaf2ff; border-color: #a9c3e9; font-weight: bold; }
QPushButton#reportButton:hover:enabled, QPushButton#secondaryAction:hover:enabled {
    background: #dbeaff; border-color: #6b92c7; }
QPushButton#faultButton:enabled { color: #a5283c; border-color: #dcb6bd; }
QPushButton#faultButton:hover:enabled { background: #fbeef0; border-color: #c67b88; }
QPushButton:disabled, QComboBox:disabled { background: #edf1f3; color: #687980;
                                           border-color: #dce4e6; }
QPushButton:focus, QComboBox:focus, QToolButton:focus { border-color: #4074c1; }
QTabBar::tab { padding: 7px 9px; color: #3d5669; margin-right: 3px; border: 1px solid transparent;
               border-radius: 5px; background: #eaf0f5; }
QTabBar::tab:hover { background: #e0edf3; }
QTabBar::tab:selected { color: #214988; background: #dce9fc; border-color: #bcd1ef;
                        font-weight: bold; }
QHeaderView::section { padding: 5px 7px; background: #e4edf4; color: #29465b; border: 0; }
QTableWidget, QPlainTextEdit { border: 1px solid #cddbe6; border-radius: 5px; }
QTableWidget::item { padding: 2px 4px; }
QPlainTextEdit { padding: 5px; }
QPlainTextEdit#inspector { background: #f4f8fb; padding: 7px 8px; border-color: #e1eaf0; }
QStatusBar { padding: 2px 8px; color: #364f5a; }
"""


def configure_application(app: QApplication) -> None:
    """Explicit light palette stays readable even on a dark desktop theme."""
    app.setApplicationName("Симулятор флоту роботів")
    locale = QLocale("uk_UA")
    QLocale.setDefault(locale)
    app.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    if app.findChild(QTranslator, "qtUkrainian") is None:
        translator = QTranslator(app)
        translator.setObjectName("qtUkrainian")
        translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        if translator.load(locale, "qtbase", "_", translations):
            app.installTranslator(translator)
    app.setStyle("Fusion")
    palette = QPalette()
    colors = {
        QPalette.ColorRole.Window: "#f1f5f9",
        QPalette.ColorRole.WindowText: "#0f172a",
        QPalette.ColorRole.Base: "#ffffff",
        QPalette.ColorRole.AlternateBase: "#f1f6fa",
        QPalette.ColorRole.Text: "#0f172a",
        QPalette.ColorRole.Button: "#e2e8f0",
        QPalette.ColorRole.ButtonText: "#0f172a",
        QPalette.ColorRole.Highlight: "#2454a6",
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.ToolTipBase: "#ffffff",
        QPalette.ColorRole.ToolTipText: "#0f172a",
    }
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    for role in (
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.WindowText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#94a3b8"))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)


def launch(
    scenario: Path | None = None,
    *,
    collision_safe: bool = False,
    smoke_seconds: float | None = None,
) -> int:
    """Start a real Qt event loop. Optional timed close is a packaging smoke hook."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    if not isinstance(app, QApplication):
        raise RuntimeError("GUI requires QApplication, not QCoreApplication")
    configure_application(app)
    window = MainWindow()
    app.aboutToQuit.connect(window.controller.shutdown)
    window.show()
    if scenario is None:
        window.load_demo()
    else:
        window.load_scenario(scenario, collision_safe=collision_safe)
    if smoke_seconds is not None:
        QTimer.singleShot(round(smoke_seconds * 1000), window.close)
    delayed_shutdown = False
    try:
        result = app.exec()
    finally:
        window.controller.shutdown()
        if not window.controller.worker.wait(10000):
            logging.error("Worker did not stop after application exit")
            # Retain Qt objects rather than destroy a running QThread, also on errors.
            delayed_shutdown = True
            window.controller.worker.wait()
    return 1 if delayed_shutdown else result
