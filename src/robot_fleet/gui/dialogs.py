"""Small input dialog; only constructs a validated immutable command payload."""

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
)

from robot_fleet.gui.commands import TaskInput
from robot_fleet.gui.uk import error_text
from robot_fleet.models.validation import Cell
from robot_fleet.navigation.grid import GridMap


class AddTaskDialog(QDialog):
    def __init__(self, grid: GridMap, position: Cell | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Нове завдання")
        self.task_id = QLineEdit()
        self.task_id.setPlaceholderText("Залиште порожнім для автоматичної нумерації")
        self.x_input = QSpinBox()
        self.x_input.setRange(0, grid.width - 1)
        self.y_input = QSpinBox()
        self.y_input.setRange(0, grid.height - 1)
        if position is not None:
            self.x_input.setValue(position[0])
            self.y_input.setValue(position[1])
        self.priority = QSpinBox()
        self.priority.setRange(0, 1000000)
        self.duration = QDoubleSpinBox()
        self.duration.setRange(0, 10000)
        self.duration.setDecimals(2)
        self.duration.setValue(5)
        self.error = QLabel()
        self.error.setStyleSheet("color: #b91c1c")
        layout = QFormLayout(self)
        layout.addRow("Код завдання", self.task_id)
        layout.addRow("X", self.x_input)
        layout.addRow("Y", self.y_input)
        layout.addRow("Пріоритет", self.priority)
        layout.addRow("Тривалість виконання, с", self.duration)
        layout.addRow(self.error)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def description(self) -> TaskInput:
        return TaskInput(
            (self.x_input.value(), self.y_input.value()),
            self.priority.value(),
            self.duration.value(),
            self.task_id.text().strip() or None,
        )

    def _validate(self) -> None:
        try:
            self.description()
        except ValueError as error:
            self.error.setText(error_text(str(error)))
        else:
            self.accept()
