"""Read-only snapshot tables; selection is presentation state, never fleet policy."""

from collections.abc import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QResizeEvent
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from robot_fleet.gui.uk import label, number_text
from robot_fleet.models import RobotState, TaskState
from robot_fleet.simulation.engine import SimulationSnapshot

_ROBOT_STATUS = {
    RobotState.IDLE: "#435b72",
    RobotState.MOVING: "#1d4ed8",
    RobotState.WORKING: "#6932b5",
    RobotState.WAITING: "#925308",
    RobotState.CHARGING: "#085f86",
    RobotState.FAILED: "#a5283c",
    RobotState.OFFLINE: "#5b6676",
}
_TASK_STATUS = {
    TaskState.WAITING: "#925308",
    TaskState.ASSIGNED: "#1d4ed8",
    TaskState.IN_PROGRESS: "#6932b5",
    TaskState.COMPLETED: "#4654a4",
    TaskState.FAILED: "#a5283c",
}


class EntityTable(QTableWidget):
    entity_selected = Signal(str)

    def __init__(
        self,
        headers: tuple[str, ...],
        *,
        stretch: int | None = None,
        compact_columns: tuple[int, ...] = (),
        compact_below: int = 0,
    ) -> None:
        super().__init__(0, len(headers))
        self._compact_columns = compact_columns
        self._compact_below = compact_below
        self.setHorizontalHeaderLabels(headers)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.setShowGrid(False)
        self.verticalHeader().setDefaultSectionSize(27)
        self.verticalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        if stretch is None:
            self.horizontalHeader().setStretchLastSection(True)
        else:
            self.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
        self.itemSelectionChanged.connect(self._selected)
        self.setAlternatingRowColors(True)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        compact = self.width() < self._compact_below
        if self._compact_columns:
            self.verticalHeader().setDefaultSectionSize(25 if compact else 27)
        for column in self._compact_columns:
            if self.isColumnHidden(column) != compact:
                self.setColumnHidden(column, compact)

    def _selected(self) -> None:
        row = self.currentRow()
        item = self.item(row, 0) if row >= 0 else None
        if item is not None:
            self.entity_selected.emit(item.text())

    def rows(self, values: Sequence[tuple[str, ...]], status_colors: Sequence[str] = ()) -> None:
        selected = self.item(self.currentRow(), 0) if self.currentRow() >= 0 else None
        selected_id = None if selected is None else selected.text()
        self.blockSignals(True)
        self.setRowCount(len(values))
        for row, columns in enumerate(values):
            for column, text in enumerate(columns):
                item = self.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    self.setItem(row, column, item)
                if item.text() != text:
                    item.setText(text)
                    item.setToolTip(text)
                if column == 1 and status_colors:
                    color = QColor(status_colors[row])
                    if item.foreground().color() != color:
                        item.setForeground(color)
            if columns[0] == selected_id:
                self.selectRow(row)
        self.blockSignals(False)

    def select_id(self, entity_id: str) -> None:
        self.blockSignals(True)
        for row in range(self.rowCount()):
            item = self.item(row, 0)
            if item is not None and item.text() == entity_id:
                self.selectRow(row)
                break
        self.blockSignals(False)


class RobotTable(EntityTable):
    def __init__(self) -> None:
        super().__init__(
            ("Робот", "Стан", "Заряд", "Завдання", "Клітина", "Пробіг"),
            stretch=1,
            compact_columns=(4, 5),
            compact_below=465,
        )

    def update_snapshot(self, snapshot: SimulationSnapshot) -> None:
        mobility = {agent.robot.id: agent.mobility for agent in snapshot.agents}
        rows = []
        colors = []
        for robot in snapshot.robots:
            info = mobility[robot.id]
            colors.append(
                _ROBOT_STATUS[RobotState.OFFLINE if info and info.removed else robot.state]
            )
            state = "Вилучено" if info and info.removed else label(robot.state)
            if (
                info
                and info.maintenance_remaining is not None
                and robot.state not in {RobotState.FAILED, RobotState.OFFLINE}
            ):
                state = {
                    RobotState.CHARGING: "На обслуговуванні",
                    RobotState.WAITING: "Очікує обслуговування",
                }.get(robot.state, "Повернення на станцію")
            rows.append(
                (
                    robot.id,
                    state,
                    f"{number_text(robot.battery)}%",
                    robot.current_task or "—",
                    str(robot.position),
                    number_text(robot.travelled_distance, "g"),
                )
            )
        self.rows(rows, colors)


class TaskTable(EntityTable):
    def __init__(self) -> None:
        super().__init__(
            (
                "Завдання",
                "Стан",
                "Пріоритет",
                "Координати",
                "Виконавець",
                "Створено",
                "Початок",
                "Завершено",
            ),
            stretch=1,
            compact_columns=(3, 5, 6, 7),
            compact_below=660,
        )

    def update_snapshot(self, snapshot: SimulationSnapshot) -> None:
        def timestamp(value: float | None) -> str:
            return "—" if value is None else number_text(value)

        self.rows(
            [
                (
                    task.id,
                    label(task.status),
                    str(task.priority),
                    str(task.position),
                    task.assigned_robot or "—",
                    timestamp(task.created_at),
                    timestamp(task.started_at),
                    timestamp(task.completed_at),
                )
                for task in snapshot.tasks
            ],
            [_TASK_STATUS[task.status] for task in snapshot.tasks],
        )


class StationTable(EntityTable):
    def __init__(self) -> None:
        super().__init__(
            ("Станція", "Місткість", "Зарядні місця", "Резервування", "Черга"),
            stretch=0,
            compact_columns=(2, 3),
            compact_below=540,
        )

    def update_snapshot(self, snapshot: SimulationSnapshot) -> None:
        occupied = {position: robot for robot, position in snapshot.occupancy}
        self.rows(
            [
                (
                    view.station.station_id,
                    str(view.station.capacity),
                    ", ".join(
                        f"{slot}: {occupied.get(slot, 'вільно')}" for slot in view.station.slots
                    ),
                    ", ".join(robot for robot, _ in view.reservations) or "—",
                    ", ".join(view.queue) or "—",
                )
                for view in snapshot.stations
            ]
        )
