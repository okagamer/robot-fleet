"""Dashboard composition and UI selection; all fleet changes are explicit commands."""

from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Slot
from PySide6.QtGui import QAction, QCloseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDockWidget,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from robot_fleet.gui.analytics_dialog import AnalyticsDialog
from robot_fleet.gui.commands import Command, CommandKind
from robot_fleet.gui.controllers import Controller
from robot_fleet.gui.dialogs import AddTaskDialog
from robot_fleet.gui.models import Failure, Frame, GuiState
from robot_fleet.gui.scenario_catalog import (
    DEMONSTRATION_GROUPS,
    LIBRARY,
    REGRESSION_GROUPS,
    scenario_entries,
)
from robot_fleet.gui.spatial_view import ROBOT_COLORS, STATION_COLOR, SpatialView
from robot_fleet.gui.suite_dialog import SuiteDialog
from robot_fleet.gui.uk import error_text, label, number_text
from robot_fleet.gui.widgets.controls import Controls
from robot_fleet.gui.widgets.event_log import EventLog
from robot_fleet.gui.widgets.metrics_panel import MetricsPanel
from robot_fleet.gui.widgets.tables import RobotTable, StationTable, TaskTable
from robot_fleet.models import CommunicationStatus, RobotState
from robot_fleet.simulation.engine import SimulationSnapshot


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Симулятор флоту роботів")
        self.menuBar().setNativeMenuBar(False)
        self.resize(1280, 800)
        self.setMinimumSize(800, 560)
        self.frame: Frame | None = None
        self.selected: tuple[str, str] | None = None
        self.last_failure: Failure | None = None
        self._closing = False
        self._analytics_dialog: AnalyticsDialog | None = None
        self._suite_dialog: SuiteDialog | None = None
        self._narrow: bool | None = None
        self._compact: bool | None = None
        self._journal_preference: bool | None = None
        self._legend_preference: bool | None = None
        self._run_id: str | None = None
        self.controller = Controller()
        self.controls = Controls()
        self.view = SpatialView()
        self.robot_table = RobotTable()
        self.task_table = TaskTable()
        self.station_table = StationTable()
        self.metrics_panel = MetricsPanel()
        self.inspector = QPlainTextEdit()
        self.inspector.setObjectName("inspector")
        self.inspector.setReadOnly(True)
        self.inspector.setPlaceholderText(
            "Оберіть робота, завдання або станцію на карті чи в таблиці."
        )
        self.battery = QProgressBar()
        self.battery.setObjectName("chargeGauge")
        self.battery.setRange(0, 100)
        self.battery.setTextVisible(False)
        self.battery.setFixedHeight(5)
        self.battery.setAccessibleName("Рівень заряду вибраного робота")
        self.battery.hide()
        self.advisory = QLabel()
        self.advisory.setObjectName("advisory")
        self.advisory.setTextFormat(Qt.TextFormat.PlainText)
        self.advisory.setWordWrap(True)
        self.advisory.hide()
        self.profile = QLabel("Оберіть сценарій у меню «Файл»")
        self.profile.setTextFormat(Qt.TextFormat.PlainText)
        self.profile.setWordWrap(True)
        self.error_banner = QLabel()
        self.error_banner.setWordWrap(True)
        self.error_banner.hide()
        self.error_banner.setStyleSheet("background: #fef2f2; color: #b91c1c; padding: 8px;")
        self.fail_button = QPushButton("Повна відмова")
        self.fail_button.setObjectName("faultButton")
        self.fail_button.setToolTip(
            "Зупинити вибраного робота й перевірити перепризначення завдання"
        )
        self.maintenance_button = QPushButton("На обслуговування")
        self.maintenance_button.setToolTip(
            "Часткова несправність: передати завдання й повернутися на станцію"
        )
        self.restore_button = QPushButton("Відновити робота")
        self.add_task_button = QPushButton("Додати завдання…")
        self.add_task_button.setObjectName("secondaryAction")
        self.add_task_button.setToolTip("Додати нове завдання на карту")
        self.edit_mode = QComboBox()
        self.edit_mode.addItems(("Огляд карти", "Додати перешкоду", "Прибрати перешкоду"))
        self.event_log = EventLog()
        self._compose()
        self._connect()
        self._availability(GuiState.NO_SCENARIO)
        self.statusBar().showMessage("Сценарій не завантажено")
        self._close_watchdog = QTimer(self)
        self._close_watchdog.setSingleShot(True)
        self._close_watchdog.timeout.connect(self._shutdown_timeout)

    def _compose(self) -> None:
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(12, 6, 12, 4)
        layout.setSpacing(9)
        header = QWidget()
        header.setObjectName("fleetHeader")
        heading = QHBoxLayout(header)
        heading.setContentsMargins(16, 8, 16, 8)
        heading.setSpacing(10)
        title = QLabel("Керування флотом")
        title.setObjectName("fleetTitle")
        self.run_state = QLabel(label(GuiState.NO_SCENARIO))
        self.run_state.setObjectName("runState")
        heading.addWidget(title)
        heading.addStretch()
        self.connected_count = QLabel("—")
        self.task_count = QLabel("—")
        for caption, value in (
            ("На зв’язку", self.connected_count),
            ("Завдань виконано", self.task_count),
        ):
            card = QWidget()
            card.setObjectName("headerStat")
            stat = QVBoxLayout(card)
            stat.setContentsMargins(10, 4, 12, 4)
            stat.setSpacing(0)
            name = QLabel(caption)
            name.setObjectName("headerCaption")
            value.setObjectName("headerValue")
            stat.addWidget(name)
            stat.addWidget(value)
            heading.addWidget(card)
        heading.addWidget(self.run_state)
        layout.addWidget(header)
        layout.addWidget(self.controls)
        layout.addWidget(self.error_banner)
        layout.addWidget(self.advisory)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(8)
        map_panel = QWidget()
        map_layout = QVBoxLayout(map_panel)
        map_layout.setContentsMargins(12, 10, 12, 10)
        map_layout.setSpacing(7)
        map_panel.setObjectName("surface")
        map_title = self.map_title = QLabel("Карта руху")
        map_title.setObjectName("sectionTitle")
        map_title.setToolTip("Поверніть або нахиліть сцену перетягуванням правою кнопкою миші.")
        map_heading = QHBoxLayout()
        map_identity = QVBoxLayout()
        map_identity.setSpacing(2)
        map_identity.addWidget(map_title)
        map_identity.addWidget(self.profile)
        map_heading.addLayout(map_identity, 1)
        self.dimensions = QLabel()
        self.dimensions.setObjectName("mapDimensions")
        map_heading.addWidget(self.dimensions)
        self.legend_button = QToolButton()
        self.legend_button.setText("Легенда")
        self.legend_button.setCheckable(True)
        self.legend_button.setChecked(True)
        for symbol, caption, factor in (
            ("−", "Зменшити масштаб", 0.8),
            ("+", "Збільшити масштаб", 1.25),
        ):
            zoom = QToolButton()
            zoom.setText(symbol)
            zoom.setAccessibleName(caption)
            zoom.setToolTip(caption)
            zoom.clicked.connect(lambda checked=False, scale=factor: self.view.zoom_by(scale))
            map_heading.addWidget(zoom)
        map_heading.addWidget(self.legend_button)
        map_layout.addLayout(map_heading)
        tools = QHBoxLayout()
        fit = QPushButton("Уся карта")
        fit.clicked.connect(self.view.fit_map)
        tools.addWidget(fit)
        tools.addWidget(self.edit_mode)
        tools.addStretch()
        tools.addWidget(self.add_task_button)
        map_layout.addLayout(tools)
        map_layout.addWidget(self.view, 1)
        states = "　".join(
            f'<span style="color:{color}">●</span> {label(state)}'
            for state, color in ROBOT_COLORS.items()
        )
        legend = QLabel(
            "▰ робот　 ■ завдання　"
            f'<span style="color:{STATION_COLOR}">▣</span> станція　'
            '<span style="color:#2563eb">━</span> маршрут<br>' + states
        )
        legend.setObjectName("mapLegend")
        legend.setToolTip(
            "Коліщатко змінює масштаб. Права кнопка повертає сцену, ліва зсуває карту."
        )
        legend.setWordWrap(True)
        map_layout.addWidget(legend)
        self.legend_button.toggled.connect(legend.setVisible)
        self.legend_button.clicked.connect(self._remember_legend)
        side = QSplitter(Qt.Orientation.Vertical)
        side.setHandleWidth(8)
        tabs = self.tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.addTab(self.robot_table, "Роботи")
        tabs.addTab(self.task_table, "Завдання")
        tabs.addTab(self.station_table, "Станції")
        metrics_scroll = QScrollArea()
        metrics_scroll.setWidgetResizable(True)
        metrics_scroll.setWidget(self.metrics_panel)
        tabs.addTab(metrics_scroll, "Показники")
        inspect_panel = QWidget()
        inspect_panel.setObjectName("surface")
        inspect_layout = QVBoxLayout(inspect_panel)
        inspect_layout.setContentsMargins(11, 10, 11, 10)
        inspect_layout.setSpacing(7)
        buttons = QHBoxLayout()
        buttons.addWidget(self.maintenance_button)
        buttons.addWidget(self.fail_button)
        buttons.addWidget(self.restore_button)
        self.context_note = QLabel()
        self.context_note.setObjectName("selectionNote")
        self.context_note.setTextFormat(Qt.TextFormat.PlainText)
        self.context_note.setWordWrap(True)
        self.context_note.hide()
        self.inspect_title = QLabel("Відомості про об’єкт")
        self.inspect_title.setTextFormat(Qt.TextFormat.PlainText)
        self.inspect_title.setObjectName("sectionTitle")
        self.inspect_title.setWordWrap(True)
        self.inspect_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        inspect_layout.addWidget(self.inspect_title)
        inspect_layout.addWidget(self.battery)
        inspect_layout.addWidget(self.context_note)
        inspect_layout.addWidget(self.inspector, 1)
        inspect_layout.addLayout(buttons)
        side.addWidget(tabs)
        side.addWidget(inspect_panel)
        side.setSizes([275, 185])
        split.addWidget(map_panel)
        split.addWidget(side)
        split.setSizes([810, 470])
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        self.setCentralWidget(root)
        dock = self.journal_dock = QDockWidget("Журнал подій", self)
        dock.installEventFilter(self)
        dock.toggleViewAction().triggered.connect(self._remember_journal)
        dock.setWidget(self.event_log)
        dock.setObjectName("event-journal")
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
        self.resizeDocks([dock], [160], Qt.Orientation.Vertical)
        file_menu = self.menuBar().addMenu("Файл")
        load = file_menu.addAction("Відкрити сценарій…")
        load.triggered.connect(self._load_dialog)
        demo = file_menu.addAction("Відкрити демонстрацію")
        demo.triggered.connect(self.load_demo)
        service_demo = file_menu.addAction("Демонстрація часткової несправності")
        service_demo.triggered.connect(
            lambda: self.load_scenario(Path(__file__).with_name("maintenance_demo.json"))
        )
        self._scenario_menu(file_menu.addMenu("Готові сценарії"))
        file_menu.addAction("Запустити набір сценаріїв…", self._show_suite)
        self.export_action = file_menu.addAction("Зберегти результати у JSON…")
        self.export_action.triggered.connect(self._export_dialog)
        self.csv_action = file_menu.addAction("Зберегти результати у CSV…")
        self.csv_action.triggered.connect(self._export_csv_dialog)
        file_menu.addSeparator()
        file_menu.addAction("Закрити", self.close)
        robot_menu = self.menuBar().addMenu("Робот")
        self.disconnect_action = robot_menu.addAction("Вимкнути зв’язок")
        self.reconnect_action = robot_menu.addAction("Відновити зв’язок")
        self.disconnect_action.triggered.connect(
            lambda: self._robot_command(CommandKind.DISCONNECT)
        )
        self.reconnect_action.triggered.connect(lambda: self._robot_command(CommandKind.RECONNECT))
        self.disconnect_action.setEnabled(False)
        self.reconnect_action.setEnabled(False)
        view_menu = self.menuBar().addMenu("Вигляд")
        view_menu.addAction("Уся карта", self.view.fit_map)
        routes = QAction("Показувати маршрути", self)
        routes.setCheckable(True)
        routes.setChecked(True)
        routes.toggled.connect(self._routes)
        view_menu.addAction(routes)
        reservations = QAction("Показувати останні резервування", self)
        reservations.setCheckable(True)
        reservations.toggled.connect(self._reservations)
        view_menu.addAction(reservations)
        view_menu.addAction(dock.toggleViewAction())
        help_menu = self.menuBar().addMenu("Довідка")
        help_menu.addAction("Подробиці останньої помилки", self._error_details)
        help_menu.addAction("Про симулятор", self._about)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Close and watched is getattr(self, "journal_dock", None):
            self._journal_preference = False
        return super().eventFilter(watched, event)

    def _remember_journal(self, visible: bool) -> None:
        self._journal_preference = visible

    def _remember_legend(self, visible: bool) -> None:
        self._legend_preference = visible

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if not hasattr(self, "journal_dock"):
            return
        narrow = event.size().width() < 1050
        if self._narrow != narrow:
            self._narrow = narrow
            self.map_title.setText("Карта" if narrow else "Карта руху")
            self.dimensions.setVisible(not narrow)
            self.add_task_button.setText("Нове завдання" if narrow else "Додати завдання…")
            self.maintenance_button.setText("На станцію" if narrow else "На обслуговування")
            self.restore_button.setText("Відновити" if narrow else "Відновити робота")
        compact = event.size().height() < 700
        if self._compact == compact:
            return
        self._compact = compact
        if self._legend_preference is None:
            self.legend_button.setChecked(not compact)
        if self._journal_preference is None:
            self.journal_dock.setVisible(not compact)

    def _connect(self) -> None:
        self.controller.updated.connect(self.update_frame)
        self.controller.failed.connect(self.show_failure)
        self.controller.acknowledged.connect(self._acknowledged)
        self.controller.stopped.connect(self._worker_stopped)
        self.controls.start.clicked.connect(lambda: self.send(Command(CommandKind.START)))
        self.controls.pause.clicked.connect(lambda: self.send(Command(CommandKind.PAUSE)))
        self.controls.step.clicked.connect(lambda: self.send(Command(CommandKind.STEP)))
        self.controls.reset.clicked.connect(lambda: self.send(Command(CommandKind.RESET)))
        self.controls.speed.currentIndexChanged.connect(self._speed)
        self.controls.report.clicked.connect(self._show_analytics)
        self.maintenance_button.clicked.connect(
            lambda: self._robot_command(CommandKind.MAINTENANCE)
        )
        self.fail_button.clicked.connect(lambda: self._robot_command(CommandKind.FAIL))
        self.restore_button.clicked.connect(lambda: self._robot_command(CommandKind.RESTORE))
        self.add_task_button.clicked.connect(self._add_task)
        self.edit_mode.currentIndexChanged.connect(self._map_edit_mode)
        self.view.cell_clicked.connect(self._edit_cell)
        self.view.selected.connect(self.select_entity)
        self.view.selection_cleared.connect(self._clear_selection)
        self.robot_table.entity_selected.connect(
            lambda entity_id: self.select_entity("robot", entity_id)
        )
        self.task_table.entity_selected.connect(
            lambda entity_id: self.select_entity("task", entity_id)
        )
        self.station_table.entity_selected.connect(
            lambda entity_id: self.select_entity("station", entity_id)
        )

    def send(self, command: Command) -> None:
        self.controller.submit(command)

    def load_scenario(self, path: Path, *, collision_safe: bool = False) -> None:
        self.send(Command(CommandKind.LOAD, path=path, collision_safe=collision_safe))

    def load_demo(self) -> None:
        self.load_scenario(Path(__file__).with_name("demo.json"), collision_safe=True)

    def _scenario_menu(self, menu: QMenu) -> None:
        for folder, title in DEMONSTRATION_GROUPS.items():
            self._scenario_actions(menu.addMenu(title), LIBRARY / folder)
        menu.addSeparator()
        regression = menu.addMenu("Набір для тестування")
        for folder, title in REGRESSION_GROUPS.items():
            self._scenario_actions(regression.addMenu(title), LIBRARY / "regression" / folder)

    def _scenario_actions(self, menu: QMenu, folder: Path) -> None:
        menu.setToolTipsVisible(True)
        for path, scenario in scenario_entries(folder):
            action = menu.addAction(scenario.name)
            action.setToolTip(
                f"Карта {scenario.grid.width} × {scenario.grid.height} клітин · "
                f"Флот із {len(scenario.robots)} роботів"
            )
            action.triggered.connect(
                lambda checked=False, selected=path: self.load_scenario(selected)
            )

    @Slot()
    def _show_suite(self) -> None:
        if self._suite_dialog is None:
            self._suite_dialog = SuiteDialog(self)
            self._suite_dialog.finished.connect(self._suite_closed)
            self._suite_dialog.run_finished.connect(self._suite_finished)
        self._suite_dialog.show()
        self._suite_dialog.raise_()
        self._suite_dialog.activateWindow()

    @Slot()
    def _suite_closed(self) -> None:
        self._suite_dialog = None

    @Slot()
    def _suite_finished(self) -> None:
        if self._closing:
            self.close()

    def _load_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Відкрити початковий сценарій", "", "Сценарії JSON (*.json)"
        )
        if path:
            self.load_scenario(Path(path))

    def _export_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Зберегти результати", "fleet-results.json", "JSON (*.json)"
        )
        if path:
            self.send(Command(CommandKind.EXPORT, path=Path(path)))

    def _export_csv_dialog(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Оберіть порожню теку для таблиць CSV")
        if path:
            self.send(Command(CommandKind.EXPORT_CSV, path=Path(path)))

    def _show_analytics(self) -> None:
        if self.frame is None or self.frame.analytics is None:
            return
        if self._analytics_dialog is not None:
            if self._analytics_dialog.report.evidence is self.frame.analytics:
                self._analytics_dialog.raise_()
                self._analytics_dialog.activateWindow()
                return
            self._analytics_dialog.close()
        dialog = AnalyticsDialog(self.frame.analytics, self)
        self._analytics_dialog = dialog
        dialog.finished.connect(self._analytics_closed)
        dialog.show()

    @Slot()
    def _analytics_closed(self) -> None:
        self._analytics_dialog = None

    def _add_task(self) -> None:
        if self.frame is None or self.frame.snapshot is None:
            return
        dialog = AddTaskDialog(self.frame.snapshot.grid)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.send(Command(CommandKind.ADD_TASK, task=dialog.description()))

    def _robot_command(self, kind: CommandKind) -> None:
        if self.selected is not None and self.selected[0] == "robot":
            self.send(Command(kind, robot_id=self.selected[1]))

    def _speed(self, index: int) -> None:
        self.send(Command(CommandKind.SPEED, speed=float(self.controls.speed.itemData(index))))

    def _edit_cell(self, x: int, y: int) -> None:
        if x < 0 or y < 0:
            self.show_failure(Failure("Оберіть клітину в межах карти", ""))
            return
        kind = (
            CommandKind.ADD_OBSTACLE
            if self.edit_mode.currentIndex() == 1
            else CommandKind.REMOVE_OBSTACLE
        )
        self.send(Command(kind, position=(x, y)))

    def _routes(self, visible: bool) -> None:
        self.view.routes_visible = visible
        self.view.update()

    def _reservations(self, visible: bool) -> None:
        self.view.reservations_visible = visible
        self.view.update()

    @Slot(int)
    def _map_edit_mode(self, index: int) -> None:
        self.view.edit_mode = index != 0

    @Slot(object)
    def update_frame(self, frame: Frame) -> None:
        self.frame = frame
        if self.run_state.text() != label(frame.state):
            self.run_state.setText(label(frame.state))
            self.run_state.setProperty("state", frame.state.value)
            self.run_state.style().unpolish(self.run_state)
            self.run_state.style().polish(self.run_state)
        snapshot = frame.snapshot
        if snapshot is not None:
            if snapshot.run_id != self._run_id:
                self._run_id = snapshot.run_id
                self.event_log.clear()
                self.selected = None
                self.inspector.clear()
                self.dimensions.setText(f"{snapshot.grid.width} × {snapshot.grid.height} клітин")
                profile = (
                    "M4 · Резервування клітин"
                    if snapshot.collision_safe
                    else "M3 · Захист від зіткнень вимкнено"
                )
                name = (
                    "Демонстрація флоту"
                    if frame.scenario_name == "m5-thesis-demo"
                    else frame.scenario_name
                )
                self.profile.setText(f"{name}   ·   {profile}")
                self.profile.setStyleSheet(
                    "font-weight: 600; color: #2454a6"
                    if snapshot.collision_safe
                    else "font-weight: 600; color: #b91c1c"
                )
            online = sum(
                r.communication_status == CommunicationStatus.CONNECTED for r in snapshot.robots
            )
            self.connected_count.setText(f"{online} / {len(snapshot.robots)}")
            if frame.metrics is not None:
                self.task_count.setText(f"{frame.metrics.completed} / {frame.metrics.tasks_total}")
            self._update_advisory(frame, snapshot, online)
            self.view.render_snapshot(snapshot)
            self.robot_table.update_snapshot(snapshot)
            self.task_table.update_snapshot(snapshot)
            self.station_table.update_snapshot(snapshot)
            if frame.metrics is not None:
                self.metrics_panel.update_metrics(frame.metrics)
            self.event_log.append_events(frame.events, frame.omitted_events)
            self.statusBar().showMessage(
                f"Модельний час {number_text(snapshot.time)} с  ·   "
                f"Крок {snapshot.ticks} • {number_text(frame.speed, 'g')}×"
                + (f" • {label(frame.outcome)}" if frame.outcome else "")
                + (
                    " • Попередження щодо часу: " + "; ".join(map(label, frame.warnings))
                    if frame.warnings
                    else ""
                )
            )
        self.controls.speed.blockSignals(True)
        index = self.controls.speed.findData(frame.speed)
        if index >= 0:
            self.controls.speed.setCurrentIndex(index)
        self.controls.speed.blockSignals(False)
        self._availability(frame.state)
        self._inspect()

    def _update_advisory(self, frame: Frame, snapshot: SimulationSnapshot, online: int) -> None:
        notes = []
        total = len(snapshot.robots)
        majority = frame.quorum_size
        if total and online < majority:
            notes.append(
                f"Бракує кворуму. Потрібна кількість голосів: {majority}. "
                f"На зв’язку {online} із {total}."
            )
            if any(
                a.robot.state == RobotState.FAILED
                and a.robot.battery > 0
                and not (a.mobility and a.mobility.removed)
                for a in snapshot.agents
            ):
                notes.append("Оберіть несправного робота в таблиці, щоб відновити його.")
        if frame.state == GuiState.BLOCKED:
            waiting = [
                f"{agent.robot.id} — {label(agent.mobility.waiting_reason).lower()}"
                for agent in snapshot.agents
                if agent.mobility
                and agent.mobility.waiting_reason
                and agent.robot.state == RobotState.WAITING
            ]
            notes.append("Симуляцію зупинено через блокування руху.")
            if waiting:
                others = f" та ще {len(waiting) - 2}" if len(waiting) > 2 else ""
                notes.append("Очікують: " + ", ".join(waiting[:2]) + others + ".")
        self.advisory.setText(" ".join(notes))
        self.advisory.setVisible(bool(notes))

    @Slot()
    def _clear_selection(self) -> None:
        self.selected = None
        self.view.clear_selection()
        self.inspector.clear()
        for table in (self.robot_table, self.task_table, self.station_table):
            table.blockSignals(True)
            table.setCurrentCell(-1, -1)
            table.clearSelection()
            table.blockSignals(False)
        self._inspect()

    @Slot(str, str)
    def select_entity(self, kind: str, entity_id: str) -> None:
        changed = self.selected != (kind, entity_id)
        self.selected = kind, entity_id
        if changed:
            self.inspector.verticalScrollBar().setValue(0)
        self.tabs.setCurrentWidget(
            {"robot": self.robot_table, "task": self.task_table, "station": self.station_table}[
                kind
            ]
        )
        self.view.select_entity(kind, entity_id)
        if kind == "robot":
            self.robot_table.select_id(entity_id)
        elif kind == "task":
            self.task_table.select_id(entity_id)
        else:
            self.station_table.select_id(entity_id)
        self._inspect()

    def _inspect(self) -> None:
        self.disconnect_action.setEnabled(False)
        self.reconnect_action.setEnabled(False)
        self.maintenance_button.setEnabled(False)
        self.fail_button.setEnabled(False)
        self.restore_button.setEnabled(False)
        if self.selected is None or self.frame is None or self.frame.snapshot is None:
            self.inspect_title.setText("Відомості про об’єкт")
            self.battery.hide()
            self.context_note.hide()
            return
        kind, entity_id = self.selected
        snapshot = self.frame.snapshot
        if kind != "robot":
            self.context_note.hide()
        self.battery.setVisible(kind == "robot")
        if kind == "robot":
            agent = next((a for a in snapshot.agents if a.robot.id == entity_id), None)
            if agent is None:
                return
            robot = agent.robot
            mobility = agent.mobility
            self.battery.setValue(round(robot.battery))
            self.battery.setToolTip(f"Заряд: {number_text(robot.battery)}%")
            self.inspect_title.setText(f"Робот {robot.id}   ·   {label(robot.state)}")
            note = ""
            if mobility and mobility.removed:
                note = "Робота вилучено з карти."
            elif robot.state == RobotState.FAILED:
                note = "Робот зупинений і займає клітину."
            elif robot.state == RobotState.OFFLINE:
                note = "Зв’язок із роботом вимкнено."
            elif mobility:
                if mobility.maintenance_remaining is not None:
                    remaining = number_text(mobility.maintenance_remaining)
                    note = f"Обслуговування · залишок ремонту {remaining} с"
                if mobility.waiting_reason:
                    note = " · ".join(filter(None, (note, label(mobility.waiting_reason))))
                if mobility.station_id:
                    note = " · ".join(filter(None, (note, f"Станція {mobility.station_id}")))
                if mobility.blocking_robot:
                    note += f" · шлях перекриває {mobility.blocking_robot}"
            self.context_note.setText(note)
            self.context_note.setVisible(bool(note))
            text = [
                f"Робот {robot.id}",
                f"Стан: {label(robot.state)}",
                f"Заряд: {number_text(robot.battery)}%",
                f"Координати: {robot.position}",
                f"Завдання: {robot.current_task or '—'}",
                f"Залишок маршруту, клітин: {len(robot.route)}",
                f"Пройдена відстань, клітин: {number_text(robot.travelled_distance, 'g')}",
                f"Зв’язок: {label(robot.communication_status)}",
            ]
            if mobility is not None:
                text += [
                    f"Причина очікування: {label(mobility.waiting_reason)}",
                    f"Очікування, кроків: {mobility.consecutive_wait_ticks}",
                    f"Шлях перекриває: {mobility.blocking_robot or '—'}",
                    f"Зарядна станція: {mobility.station_id or '—'}",
                    f"Вилучено: {label(mobility.removed)}",
                ]
                if mobility.maintenance_remaining is not None:
                    remaining = number_text(mobility.maintenance_remaining)
                    text.insert(2, f"Обслуговування: залишилося {remaining} с на станції")
            for record in agent.ownership:
                if record.task_id == robot.current_task:
                    text += [
                        f"Епоха призначення: {record.epoch}",
                        f"Підтверджений виконавець: {record.owner_id or '—'}",
                    ]
                    if record.certificate:
                        expiry = number_text(record.certificate.proposal.expires_at)
                        text.append(f"Оренда чинна до {expiry} с")
            text.append(
                "Стан сусідів: "
                + ", ".join(f"{peer.peer_id}: {label(peer.liveness)}" for peer in agent.peers)
            )
            active = (
                self.frame.state != GuiState.ERROR
                and not self._closing
                and not (mobility and mobility.removed)
            )
            self.disconnect_action.setEnabled(
                bool(active and robot.state not in {RobotState.OFFLINE, RobotState.FAILED})
            )
            self.reconnect_action.setEnabled(bool(active and robot.state == RobotState.OFFLINE))
            self.maintenance_button.setEnabled(
                bool(
                    active
                    and self.frame.maintenance_available
                    and mobility
                    and mobility.maintenance_remaining is None
                    and robot.state not in {RobotState.OFFLINE, RobotState.FAILED}
                )
            )
            self.fail_button.setEnabled(bool(active and robot.state != RobotState.FAILED))
            self.restore_button.setEnabled(
                bool(
                    active
                    and robot.battery > 0
                    and robot.state in {RobotState.FAILED, RobotState.OFFLINE}
                )
            )
        elif kind == "task":
            task = next((t for t in snapshot.tasks if t.id == entity_id), None)
            if task is None:
                return
            self.inspect_title.setText(f"Завдання {task.id}   ·   {label(task.status)}")
            text = [f"Завдання {task.id}"]
            for key, value in asdict(task).items():
                display = label(value) if key == "status" or not isinstance(value, str) else value
                text.append(f"{label(key)}: {display}")
        else:
            view = next((v for v in snapshot.stations if v.station.station_id == entity_id), None)
            if view is None:
                return
            self.inspect_title.setText(f"Зарядна станція {entity_id}")
            text = [
                f"Станція {entity_id}",
                f"Місткість: {view.station.capacity}",
                f"Зарядні місця: {view.station.slots}",
                f"Швидкість заряджання: {number_text(view.station.charging_rate, 'g')} %/с",
                f"Резервування: {', '.join(r for r, _ in view.reservations) or '—'}",
                f"Черга: {', '.join(view.queue) or '—'}",
            ]
        details = "\n".join(text[1:])
        if details != self.inspector.toPlainText():
            scroll = self.inspector.verticalScrollBar()
            position = scroll.value()
            self.inspector.setPlainText(details)
            scroll.setValue(position)

    def _availability(self, state: GuiState) -> None:
        self.controls.set_state(state)
        self.controls.report.setEnabled(
            state in {GuiState.COMPLETED, GuiState.BLOCKED, GuiState.PAUSED}
            and self.frame is not None
            and self.frame.analytics is not None
        )
        editable = state not in {GuiState.NO_SCENARIO, GuiState.ERROR}
        self.add_task_button.setEnabled(editable)
        self.edit_mode.setEnabled(editable)
        self.export_action.setEnabled(state != GuiState.NO_SCENARIO)
        self.csv_action.setEnabled(editable)
        if self._closing:
            self.controls.setEnabled(False)
            self.view.setEnabled(False)

    @Slot(object)
    def show_failure(self, failure: Failure) -> None:
        self.last_failure = failure
        self.error_banner.setText(error_text(failure.message))
        self.error_banner.show()
        if failure.fatal:
            self._availability(GuiState.ERROR)
        self.statusBar().showMessage("Помилка: " + error_text(failure.message))

    @Slot(object)
    def _acknowledged(self, result: tuple[Command, bool]) -> None:
        command, accepted = result
        if accepted:
            self.error_banner.hide()
            if command.kind in {CommandKind.EXPORT, CommandKind.EXPORT_CSV}:
                self.statusBar().showMessage(f"Результати збережено: {command.path}", 5000)

    def _error_details(self) -> None:
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Подробиці помилки")
        dialog.setText(
            "Помилок не зафіксовано"
            if self.last_failure is None
            else error_text(self.last_failure.message)
        )
        if self.last_failure is not None:
            dialog.setDetailedText(self.last_failure.traceback or self.last_failure.message)
        dialog.exec()

    def _about(self) -> None:
        QMessageBox.information(
            self,
            "Про симулятор",
            "Роботи розподіляють завдання через аукціони. "
            "Право виконання підтверджує більшість флоту.\n"
            "На карті показано стан роботів, маршрути й зарядні станції.\n"
            "Модель перевіряє зайнятість клітин і місткість станцій. "
            "Результати стосуються дискретного симулятора.",
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._suite_dialog is not None:
            if self._suite_dialog.is_running():
                self._closing = True
                self._suite_dialog.cancel()
                event.ignore()
                return
            self._suite_dialog.close()
        if self._analytics_dialog is not None:
            self._analytics_dialog.close()
        if self.controller.worker.isRunning():
            self._closing = True
            widget = self.centralWidget()
            if widget is not None:
                widget.setEnabled(False)
            self.statusBar().showMessage("Завершуємо роботу роботів і мережі…")
            self.controller.shutdown()
            self._close_watchdog.start(10000)
            event.ignore()
        else:
            event.accept()

    @Slot()
    def _worker_stopped(self) -> None:
        self.controller.worker.wait(1000)
        self._close_watchdog.stop()
        if self._closing:
            self.close()
        else:
            self.show_failure(
                Failure(
                    "Симуляція несподівано зупинилась. Закрийте й знову відкрийте вікно.", "", True
                )
            )

    def _shutdown_timeout(self) -> None:
        self.show_failure(
            Failure(
                "Завершення триває понад 10 секунд.  Вікно закриється після зупинки симуляції.",
                "",
                True,
            )
        )
