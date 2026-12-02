"""An append-only observer; actors never read this journal to make decisions."""

from collections.abc import Callable
from dataclasses import replace

from robot_fleet.models.events import TRAFFIC_COUNTER_EVENTS, DomainEvent, EventKind, EventValue
from robot_fleet.simulation.clock import VirtualClock


class EventJournal:
    def __init__(
        self,
        clock: VirtualClock,
        run_id: str,
        *,
        on_event: Callable[[DomainEvent], None] | None = None,
    ) -> None:
        self.clock = clock
        self.run_id = run_id
        self._events: list[DomainEvent] = []
        self._metric_events: list[DomainEvent] = []
        self._assignment_counts: dict[str, int] = {}
        self._on_event = on_event

    @property
    def events(self) -> tuple[DomainEvent, ...]:
        return tuple(self._events)

    @property
    def metric_events(self) -> tuple[DomainEvent, ...]:
        return tuple(self._metric_events)

    def tail_since(self, cursor: int, limit: int) -> tuple[int, tuple[DomainEvent, ...], int]:
        """Return the end cursor, bounded suffix and number omitted from this interval."""
        end = len(self._events)
        start = max(cursor, end - limit)
        return end, tuple(self._events[start:]), start - cursor

    def _append(self, event: DomainEvent) -> None:
        self._events.append(event)
        if event.kind not in TRAFFIC_COUNTER_EVENTS:
            self._metric_events.append(event)

    def emit(
        self,
        kind: EventKind,
        robot_id: str | None = None,
        task_id: str | None = None,
        details: tuple[tuple[str, EventValue], ...] = (),
    ) -> None:
        self._append(
            DomainEvent(
                self.run_id,
                len(self._events),
                self.clock.time,
                kind,
                robot_id,
                task_id,
                details,
            )
        )

        if self._on_event is not None:
            self._on_event(self._events[-1])
        if kind == EventKind.TASK_ASSIGNED and task_id is not None:
            attempt = self._assignment_counts.get(task_id, 0) + 1
            self._assignment_counts[task_id] = attempt
            if attempt > 1:
                self.emit(EventKind.TASK_REALLOCATED, robot_id, task_id, (("attempt", attempt),))

    def assignment_count(self, task_id: str) -> int:
        """Observer-only historical count, never an actor admission input."""
        return self._assignment_counts.get(task_id, 0)

    def ingest(self, event: DomainEvent) -> None:
        self._append(replace(event, sequence=len(self._events)))
