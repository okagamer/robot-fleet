"""Bounded event presentation. Export retains the full core journal."""

from collections import deque

from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from robot_fleet.gui.uk import event_details, label, number_text
from robot_fleet.gui.widgets.tables import EntityTable
from robot_fleet.models.events import DomainEvent, EventKind

IMPORTANT = frozenset(
    {
        EventKind.TASK_CREATED,
        EventKind.AUCTION_STARTED,
        EventKind.TASK_AWARDED,
        EventKind.TASK_ASSIGNED,
        EventKind.TASK_REALLOCATED,
        EventKind.TASK_COMPLETED,
        EventKind.TASK_REQUEUED,
        EventKind.ROBOT_DISCONNECTED,
        EventKind.ROBOT_CONNECTED,
        EventKind.MAINTENANCE_UNAVAILABLE,
        EventKind.MAINTENANCE_REQUESTED,
        EventKind.MAINTENANCE_STARTED,
        EventKind.MAINTENANCE_COMPLETED,
        EventKind.ROBOT_FAILED,
        EventKind.ROBOT_RESTORED,
        EventKind.DEADLOCK_DETECTED,
        EventKind.DEADLOCK_RESOLVED,
        EventKind.CHARGING_STARTED,
        EventKind.CHARGING_COMPLETED,
        EventKind.MOTION_BLOCKED,
        EventKind.ENERGY_FAILURE,
        EventKind.ROBOT_YIELDED,
        EventKind.OBSTACLE_ADDED,
        EventKind.OBSTACLE_REMOVED,
    }
)


class EventLog(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.history: deque[DomainEvent] = deque(maxlen=1500)
        self.all_events = QCheckBox("Зв’язок і рух")
        self.notice = QLabel("Повна історія доступна в експорті JSON.")
        self.notice.setObjectName("muted")
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Код робота або завдання")
        self.search.setAccessibleName("Фільтр журналу за кодом")
        self.search.setMaximumWidth(230)
        self.table = EntityTable(("Час, с", "Подія", "Робот", "Завдання", "Подробиці"))
        self.table.verticalHeader().setDefaultSectionSize(23)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(5)
        filters = QHBoxLayout()
        filters.addWidget(self.search)
        filters.addWidget(self.all_events)
        filters.addStretch()
        filters.addWidget(self.notice)
        layout.addLayout(filters)
        layout.addWidget(self.table)
        self.all_events.toggled.connect(self.refresh)
        self.search.textChanged.connect(self.refresh)

    def append_events(self, events: tuple[DomainEvent, ...], omitted: int = 0) -> None:
        self.history.extend(events)
        if omitted:
            self.notice.setText(
                f"Пропущено подій у вікні: {omitted}. Повна історія доступна в JSON."
            )
        if events:
            self.refresh()

    def clear(self) -> None:
        self.history.clear()
        self.search.clear()
        self.notice.setText("Повна історія доступна в експорті JSON.")
        self.refresh()

    def refresh(self) -> None:
        show_all = self.all_events.isChecked()
        events = [event for event in self.history if show_all or event.kind in IMPORTANT]
        query = self.search.text().strip().casefold()
        if query:
            events = [
                e
                for e in events
                if query in (e.robot_id or "").casefold() or query in (e.task_id or "").casefold()
            ]
        self.table.rows(
            [
                (
                    f"{number_text(event.timestamp)}",
                    label(event.kind),
                    event.robot_id or "—",
                    event.task_id or "—",
                    event_details(event.details),
                )
                for event in events[-300:]
            ]
        )
        self.table.scrollToBottom()
