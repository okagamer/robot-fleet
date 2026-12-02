"""Control availability is UI lifecycle only, not task or movement policy."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QWidget

from robot_fleet.gui.models import GuiState
from robot_fleet.gui.uk import number_text


class Controls(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("simulationControls")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.start = QPushButton("Запустити")
        self.start.setObjectName("simulationStart")
        self.start.setMinimumWidth(126)
        self.pause = QPushButton("Пауза")
        self.step = QPushButton("Один крок")
        self.reset = QPushButton("Скинути")
        self.report = QPushButton("Сформувати звіт")
        self.report.setObjectName("reportButton")
        self.report.setToolTip("Доступно після завершення або зупинки запуску")
        self.report.setEnabled(False)
        self.speed = QComboBox()
        self.speed.setAccessibleName("Швидкість симуляції")
        self.speed.setToolTip("Темп симуляції відносно модельного часу")
        self.speed.setMinimumContentsLength(4)
        for value in (0.25, 0.5, 1, 2, 5, 10):
            self.speed.addItem(f"{number_text(value, 'g')}×", value)
        self.speed.setCurrentIndex(2)
        speed_group = QWidget()
        speed_group.setObjectName("speedControl")
        speed_layout = QHBoxLayout(speed_group)
        speed_layout.setContentsMargins(9, 3, 3, 3)
        speed_layout.setSpacing(7)
        speed_label = QLabel("Швидкість")
        speed_label.setObjectName("speedLabel")
        speed_label.setBuddy(self.speed)
        speed_layout.addWidget(speed_label)
        speed_layout.addWidget(self.speed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)
        for widget in (self.start, self.pause, speed_group, self.step, self.reset):
            layout.addWidget(widget)
        layout.addStretch()
        layout.addWidget(self.report)
        self.set_state(GuiState.NO_SCENARIO)

    def set_state(self, state: GuiState) -> None:
        self.start.setText("Продовжити" if state == GuiState.PAUSED else "Запустити")
        self.start.setEnabled(state in {GuiState.READY, GuiState.PAUSED})
        self.pause.setEnabled(state == GuiState.RUNNING)
        self.step.setEnabled(state in {GuiState.READY, GuiState.PAUSED})
        self.reset.setEnabled(state != GuiState.NO_SCENARIO)
        self.speed.setEnabled(state not in {GuiState.NO_SCENARIO, GuiState.ERROR})
