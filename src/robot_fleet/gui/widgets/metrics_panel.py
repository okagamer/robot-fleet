"""Live labels use the core MetricsSummary verbatim; no independent calculations."""

from PySide6.QtWidgets import QGridLayout, QLabel, QWidget

from robot_fleet.gui.uk import number_text
from robot_fleet.simulation.metrics import MetricsSummary

FIELDS = (
    ("elapsed", "Модельний час, с"),
    ("robots_total", "Роботів"),
    ("tasks_total", "Усього завдань"),
    ("completed", "Завершено"),
    ("assigned", "Призначено"),
    ("in_progress", "У роботі"),
    ("total_distance", "Пробіг, клітин"),
    ("auctions", "Аукціони"),
    ("reassignments", "Перепризначення"),
    ("messages_dropped", "Втрачено повідомлень"),
    ("movement_conflicts", "Конфлікти руху"),
    ("movement_intents_denied", "Відхилено переміщень"),
    ("deadlocks_detected", "Виявлено блокувань"),
    ("deadlocks_resolved", "Усунено блокувань"),
    ("total_movement_wait_time", "Очікування роботів, с"),
    ("charging_sessions", "Сеанси заряджання"),
    ("charger_wait_time", "Очікування станції, с"),
)


class MetricsPanel(QWidget):
    def __init__(self) -> None:
        super().__init__()
        layout = QGridLayout(self)
        self.values: dict[str, QLabel] = {}
        for index, (key, caption) in enumerate(FIELDS):
            row, column = index // 2, (index % 2) * 2
            value = QLabel("—")
            value.setStyleSheet("font-weight: 600; color: #1d4ed8;")
            layout.addWidget(QLabel(caption), row, column)
            layout.addWidget(value, row, column + 1)
            self.values[key] = value

    def update_metrics(self, summary: MetricsSummary) -> None:
        for key, _ in FIELDS:
            value = getattr(summary, key)
            self.values[key].setText(number_text(value) if isinstance(value, float) else str(value))
