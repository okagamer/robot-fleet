"""Task records and checked lifecycle transitions, independent of allocation."""

from dataclasses import dataclass, replace
from enum import StrEnum

from robot_fleet.models.validation import Cell, cell, identifier, integer, number


class TaskState(StrEnum):
    WAITING = "WAITING"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class Task:
    """A task replica record with timestamps in simulated seconds.

    Larger priority values are more urgent. Assignment timestamps describe the
    current attempt; requeue clears them. Historical waiting/attempt durations
    will be collected from events, not inferred from this latest record.
    """

    id: str
    position: Cell
    priority: int = 1
    status: TaskState = TaskState.WAITING
    assigned_robot: str | None = None
    created_at: float = 0.0
    service_duration: float = 5.0
    assigned_at: float | None = None
    started_at: float | None = None
    completed_at: float | None = None
    updated_at: float | None = None
    attempt_count: int = 0
    version: int = 0

    @property
    def last_updated_at(self) -> float:
        return max(
            timestamp
            for timestamp in (
                self.created_at,
                self.assigned_at,
                self.started_at,
                self.completed_at,
                self.updated_at,
            )
            if timestamp is not None
        )

    def __post_init__(self) -> None:
        identifier("task ID", self.id)
        cell("task position", self.position)
        integer("priority", self.priority)
        integer("attempt_count", self.attempt_count)
        integer("version", self.version)
        number("created_at", self.created_at)
        number("service_duration", self.service_duration, positive=True)
        if not isinstance(self.status, TaskState):
            raise ValueError("status must be a TaskState")
        if self.assigned_robot is not None:
            identifier("assigned_robot", self.assigned_robot)
        previous = self.created_at
        for name, timestamp in (
            ("assigned_at", self.assigned_at),
            ("started_at", self.started_at),
            ("completed_at", self.completed_at),
            ("updated_at", self.updated_at),
        ):
            if timestamp is not None:
                number(name, timestamp)
                if timestamp < previous:
                    raise ValueError("task timestamps must be chronological")
                previous = timestamp
        if self.status == TaskState.WAITING:
            if any(
                v is not None
                for v in (self.assigned_robot, self.assigned_at, self.started_at, self.completed_at)
            ):
                raise ValueError("WAITING tasks cannot retain an assignment")
        if self.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS, TaskState.COMPLETED}:
            if self.assigned_robot is None or self.assigned_at is None or self.attempt_count == 0:
                raise ValueError("assigned tasks require an owner, timestamp and attempt")
        if self.started_at is not None and self.assigned_at is None:
            raise ValueError("started tasks require an assignment timestamp")
        if (self.assigned_at is None) != (self.assigned_robot is None):
            raise ValueError("assignment timestamp and owner must be present together")
        if self.assigned_robot is not None and self.attempt_count == 0:
            raise ValueError("an owner requires a recorded assignment attempt")
        if self.status == TaskState.ASSIGNED and self.started_at is not None:
            raise ValueError("ASSIGNED tasks cannot have a start timestamp")
        if self.status in {TaskState.IN_PROGRESS, TaskState.COMPLETED} and self.started_at is None:
            raise ValueError("executed tasks require a start timestamp")
        if (self.status == TaskState.COMPLETED) != (self.completed_at is not None):
            raise ValueError("only COMPLETED tasks must have a completion timestamp")

    def _check(self, allowed: set[TaskState], at: float) -> None:
        if self.status not in allowed:
            raise ValueError(f"invalid task transition from {self.status}")
        number("transition time", at)
        if at < self.last_updated_at:
            raise ValueError("transition time cannot go backwards")

    def assign(self, robot_id: str, at: float) -> "Task":
        """Record an assignment; callers must separately verify ownership leases."""
        self._check({TaskState.WAITING}, at)
        return replace(
            self,
            status=TaskState.ASSIGNED,
            assigned_robot=robot_id,
            assigned_at=at,
            updated_at=at,
            attempt_count=self.attempt_count + 1,
            version=self.version + 1,
        )

    def start(self, at: float) -> "Task":
        self._check({TaskState.ASSIGNED}, at)
        return replace(
            self,
            status=TaskState.IN_PROGRESS,
            started_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def complete(self, at: float) -> "Task":
        """Record completion; elapsed service is enforced by the execution layer."""
        self._check({TaskState.IN_PROGRESS}, at)
        return replace(
            self,
            status=TaskState.COMPLETED,
            completed_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def requeue(self, at: float) -> "Task":
        """Release an interrupted attempt without making the task terminally failed."""
        self._check({TaskState.ASSIGNED, TaskState.IN_PROGRESS}, at)
        return replace(
            self,
            status=TaskState.WAITING,
            assigned_robot=None,
            assigned_at=None,
            started_at=None,
            updated_at=at,
            version=self.version + 1,
        )

    def fail(self, at: float) -> "Task":
        """Mark cancellation or exhausted retry/deadline policy as terminal failure."""
        self._check({TaskState.WAITING, TaskState.ASSIGNED, TaskState.IN_PROGRESS}, at)
        return replace(self, status=TaskState.FAILED, updated_at=at, version=self.version + 1)
