"""Modeless control of the separate headless scenario-suite process."""

import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QCloseEvent, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from robot_fleet.analytics.evidence import STATUS
from robot_fleet.gui.scenario_catalog import SUITE_SELECTIONS
from robot_fleet.gui.spatial_view import SpatialView
from robot_fleet.gui.uk import number_text
from robot_fleet.simulation.suite_watch import decode_map

_STATES = {key.value: label for key, label in STATUS.items()} | {
    "QUEUED": "У черзі",
    "RUNNING": "Триває",
    "CANCELLED": "Скасовано",
    "ERROR": "Помилка",
}
_STATE_COLORS = {
    "RUNNING": "#1d4ed8",
    "COMPLETED": "#4654a4",
    "BLOCKED": "#925308",
    "TIME_LIMIT": "#925308",
    "ERROR": "#a5283c",
}


@dataclass(slots=True)
class _RunRow:
    index: int
    name: str
    tasks: int
    state: str = "QUEUED"
    completed: int = 0
    frame: dict[str, Any] | None = None
    matched: bool | None = None


class SuiteDialog(QDialog):
    run_finished = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Пакетний запуск сценаріїв")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1100, 640)
        self.setMinimumSize(750, 460)
        self.destination: Path | None = None
        self._closing = False
        self._cancelled = False
        self._summary: tuple[int, int] | None = None
        self._rows: dict[str, _RunRow] = {}
        self._paths: list[str] = []
        self._dirty: set[str] = set()
        self._shown_frame: dict[str, Any] | None = None
        self._display_timer = QTimer(self, singleShot=True, interval=100)
        self._display_timer.timeout.connect(self._display_updates)

        self.process = QProcess(self)
        process_env = QProcessEnvironment.systemEnvironment()
        process_env.insert("PYTHONIOENCODING", "utf-8")
        self.process.setProcessEnvironment(process_env)
        self.process.readyReadStandardOutput.connect(self._read_progress)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)
        self._kill_timer = QTimer(self, singleShot=True, interval=5000)
        self._kill_timer.timeout.connect(self.process.kill)

        self.group = QComboBox()
        for key, title in SUITE_SELECTIONS.items():
            self.group.addItem(title, key)
        self.jobs = QSpinBox()
        self.jobs.setRange(1, 100)
        self.jobs.setValue(100)
        self.jobs.setMaximumWidth(110)
        self.jobs.setAccessibleName("Кількість одночасних симуляцій")
        self.jobs.setToolTip("Решта сценаріїв чекає, якщо всі місця зайнято.")
        self.folder = QLineEdit(str(Path.cwd() / "results"))
        self.folder.setReadOnly(True)
        self.browse = QPushButton("Огляд…")
        self.browse.clicked.connect(self._choose_directory)
        location = QHBoxLayout()
        location.addWidget(self.folder, 1)
        location.addWidget(self.browse)
        form = QFormLayout()
        form.addRow("Сценарії", self.group)
        form.addRow("Одночасно", self.jobs)
        form.addRow("Зберегти в", location)

        self.status = QLabel("Виберіть набір і запустіть перевірку.")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("Сценарій", "Стан", "Час", "Завдання"))
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.currentItemChanged.connect(self._show_preview)
        self.map = SpatialView()
        self.map.selected.connect(self.map.select_entity)
        self.preview_status = QLabel("Виберіть сценарій для перегляду 3D-карти.")
        self.preview_status.setObjectName("sectionTitle")
        self.preview_status.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_status.setWordWrap(True)
        preview = QWidget()
        preview_layout = QVBoxLayout(preview)
        preview_layout.setContentsMargins(6, 0, 0, 0)
        preview_layout.addWidget(self.preview_status)
        preview_layout.addWidget(self.map, 1)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.table)
        split.addWidget(preview)
        split.setSizes([490, 590])
        split.setChildrenCollapsible(False)
        self.start = QPushButton("Запустити серію")
        self.start.setObjectName("primaryButton")
        self.start.clicked.connect(self._start)
        self.stop = QPushButton("Скасувати")
        self.stop.clicked.connect(self.cancel)
        self.report = QPushButton("Відкрити звіт")
        self.report.setEnabled(False)
        self.report.clicked.connect(self._open_report)
        close = QPushButton("Закрити")
        close.clicked.connect(self.close)
        controls = QHBoxLayout()
        for button in (self.start, self.stop, self.report):
            controls.addWidget(button)
        controls.addStretch()
        controls.addWidget(close)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.bar)
        layout.addWidget(self.status)
        layout.addWidget(split, 1)
        layout.addLayout(controls)
        self._busy(False)

    def is_running(self) -> bool:
        return self.process.state() != QProcess.ProcessState.NotRunning

    def _busy(self, busy: bool) -> None:
        self.group.setEnabled(not busy)
        self.jobs.setEnabled(not busy)
        self.browse.setEnabled(not busy)
        self.start.setEnabled(not busy)
        self.stop.setEnabled(busy)

    @Slot()
    def _choose_directory(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Папка для звітів", self.folder.text())
        if folder:
            self.folder.setText(folder)

    @Slot()
    def _start(self) -> None:
        if self.is_running():
            return
        group = self.group.currentData()
        if not isinstance(group, str):
            return
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.destination = Path(self.folder.text()) / f"fleet-suite-{timestamp}-{uuid4().hex[:6]}"
        self._cancelled = False
        self._summary = None
        self._display_timer.stop()
        self._rows.clear()
        self._paths.clear()
        self._dirty.clear()
        self.table.setRowCount(0)
        self._show_preview()
        self._busy(True)
        self.report.setEnabled(False)
        self.bar.setRange(0, 0)
        self.status.setText("Підготовка сценаріїв…")
        self.process.start(
            sys.executable,
            [
                "-m",
                "robot_fleet",
                "scenario-suite",
                "--group",
                group,
                "--output",
                str(self.destination),
                "--jobs",
                str(self.jobs.value()),
                "--watch",
            ],
        )

    @Slot()
    def _read_progress(self) -> None:
        while self.process.canReadLine():
            try:
                data = json.loads(bytes(self.process.readLine().data()))
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            if {"matched", "scenarios"} <= data.keys():
                self._summary = (data["matched"], data["scenarios"])
            elif "cases" in data and not self._cancelled:
                self._populate(data["cases"])
            elif "frame" in data and not self._cancelled:
                self._receive_frame(data)
            elif {"done", "total", "scenario"} <= data.keys() and not self._cancelled:
                done, total = data["done"], data["total"]
                self.bar.setRange(0, total)
                self.bar.setValue(done)
                row = self._rows[data["path"]]
                row.state = data["status"]
                row.matched = data["matched"]
                self._mark_dirty(data["path"])

    def _populate(self, cases: list[dict[str, Any]]) -> None:
        self._paths = [case["path"] for case in cases]
        self.table.setRowCount(len(cases))
        self.bar.setRange(0, len(cases))
        self.bar.setValue(0)
        self.status.setText("Сценарії запускаються…")
        for index, case in enumerate(cases):
            path, scenario, tasks = case["path"], case["scenario"], case["tasks"]
            self._rows[path] = _RunRow(index, scenario, tasks)
            for column, text in enumerate((scenario, "У черзі", "—", f"0 / {tasks}")):
                item = QTableWidgetItem(text)
                if column == 0:
                    item.setToolTip(scenario)
                self.table.setItem(index, column, item)
        if cases:
            self.table.setCurrentCell(0, 0)

    def _receive_frame(self, data: dict[str, Any]) -> None:
        path = data["path"]
        row = self._rows[path]
        row.frame = data["frame"]
        row.completed = data["completed"]
        row.state = "RUNNING"
        self._mark_dirty(path)

    def _mark_dirty(self, path: str) -> None:
        self._dirty.add(path)
        if not self._display_timer.isActive():
            self._display_timer.start()

    @Slot()
    def _display_updates(self) -> None:
        for path in self._dirty:
            row = self._rows[path]
            label = "Розбіжність" if row.matched is False else _STATES.get(row.state, row.state)
            elapsed = f"{number_text(row.frame['time'])} с" if row.frame else "—"
            for column, text in enumerate((label, elapsed, f"{row.completed} / {row.tasks}"), 1):
                item = self.table.item(row.index, column)
                assert item is not None
                if item.text() != text:
                    item.setText(text)
                if column == 1:
                    color = (
                        "#a5283c"
                        if row.matched is False
                        else _STATE_COLORS.get(row.state, "#425b71")
                    )
                    if item.foreground().color().name() != color:
                        item.setForeground(QColor(color))
        self._dirty.clear()
        if self.is_running() and not self._cancelled and self._rows:
            running = sum(row.state == "RUNNING" for row in self._rows.values())
            queued = sum(row.state == "QUEUED" for row in self._rows.values())
            self.status.setText(
                "Зберігаємо звіт…"
                if not (running or queued)
                else f"Працюють {running} · У черзі {queued} · Завершилися {self.bar.value()}"
            )
        self._show_preview()

    @Slot()
    def _show_preview(self) -> None:
        index = self.table.currentRow()
        if not 0 <= index < len(self._paths):
            self.preview_status.setText("Виберіть сценарій для перегляду 3D-карти.")
            self._shown_frame = None
            self.map.clear_snapshot()
            return
        row = self._rows.get(self._paths[index])
        if row is None:
            return
        state = _STATES.get(row.state, row.state)
        self.preview_status.setText(f"{row.name} · {state}")
        if row.frame is not self._shown_frame:
            self._shown_frame = row.frame
            if row.frame is None:
                self.map.clear_snapshot()
            else:
                self.map.render_snapshot(decode_map(row.frame))

    @Slot()
    def cancel(self) -> None:
        if self.is_running() and not self._cancelled:
            self._cancelled = True
            self.stop.setEnabled(False)
            self.status.setText("Скасовуємо пакетний запуск…")
            self.process.terminate()
            self._kill_timer.start()

    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._kill_timer.stop()
            self.status.setText("Не вдалося запустити процес пакетної перевірки.")
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            self._busy(False)
            self.run_finished.emit()
            if self._closing:
                self.close()

    def _finished(self, code: int, status: QProcess.ExitStatus) -> None:
        self._kill_timer.stop()
        self._read_progress()
        errors = bytes(self.process.readAllStandardError().data()).decode("utf-8", errors="replace")
        self._busy(False)
        if self._cancelled:
            for key, row in self._rows.items():
                if row.state in {"RUNNING", "QUEUED"}:
                    row.state = "CANCELLED"
                    self._dirty.add(key)
        self._display_timer.stop()
        self._display_updates()
        path = self.destination / "report.html" if self.destination else None
        if path and path.is_file() and status == QProcess.ExitStatus.NormalExit and code in (0, 1):
            self.report.setEnabled(True)
            matched, total = self._summary or (0, 0)
            self.status.setText(f"Перевірку пройдено для {matched} із {total} сценаріїв.\n{path}")
            self.bar.setRange(0, 100)
            self.bar.setValue(100)
        else:
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            if self._cancelled or code == 130:
                self.status.setText("Пакетний запуск скасовано.")
            else:
                last_line = errors.strip().splitlines()
                detail = last_line[-1][:240] if last_line else self.process.errorString()
                self.status.setText(f"Не вдалося завершити пакетний запуск. {detail}")
        self.run_finished.emit()
        if self._closing:
            self.close()

    @Slot()
    def _open_report(self) -> None:
        if self.destination is not None:
            path = self.destination / "report.html"
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                self.status.setText(f"Відкрийте HTML-звіт у браузері.\n{path}")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.is_running():
            self._closing = True
            event.ignore()
            self.cancel()
        else:
            super().closeEvent(event)
