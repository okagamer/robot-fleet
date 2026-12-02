"""Validated, immutable external inputs; never used to assign a task owner."""

from dataclasses import dataclass
from enum import StrEnum

from robot_fleet.models.task import Task, TaskState
from robot_fleet.models.validation import Cell, cell, identifier, number


class ActionKind(StrEnum):
    TASK_ARRIVAL = "TASK_ARRIVAL"
    MAINTENANCE = "MAINTENANCE"
    ROBOT_FAILURE = "ROBOT_FAILURE"
    ROBOT_RESTORE = "ROBOT_RESTORE"
    DISCONNECT = "DISCONNECT"
    RECONNECT = "RECONNECT"
    LINK_BLOCK = "LINK_BLOCK"
    LINK_RESTORE = "LINK_RESTORE"
    OBSTACLE_ADD = "OBSTACLE_ADD"
    OBSTACLE_REMOVE = "OBSTACLE_REMOVE"
    REMOVE_ROBOT = "REMOVE_ROBOT"


@dataclass(frozen=True, slots=True)
class ScheduledAction:
    """Applied at the first tick boundary at or after ``at`` (seconds).

    Input order breaks ties at equal times. Restore does not recharge batteries.
    Task arrival seeds a single local replica, then relies on messages for discovery.
    """

    at: float
    kind: ActionKind
    robot_id: str | None = None
    peer_id: str | None = None
    task: Task | None = None
    position: Cell | None = None

    def __post_init__(self) -> None:
        number("action time", self.at)
        if not isinstance(self.kind, ActionKind):
            raise ValueError("action kind must be ActionKind")
        robot_kinds = {
            ActionKind.MAINTENANCE,
            ActionKind.ROBOT_FAILURE,
            ActionKind.REMOVE_ROBOT,
            ActionKind.ROBOT_RESTORE,
            ActionKind.DISCONNECT,
            ActionKind.RECONNECT,
            ActionKind.LINK_BLOCK,
            ActionKind.LINK_RESTORE,
        }
        if self.kind in robot_kinds:
            if self.robot_id is None:
                raise ValueError("robot action requires robot_id")
            identifier("action robot", self.robot_id)
        elif self.robot_id is not None:
            identifier("action robot", self.robot_id)
            if self.kind != ActionKind.TASK_ARRIVAL:
                raise ValueError("only arrival/link/robot actions have robot IDs")
        if self.kind in {ActionKind.LINK_BLOCK, ActionKind.LINK_RESTORE}:
            if self.peer_id is None:
                raise ValueError("link action requires peer_id")
            identifier("action peer", self.peer_id)
            if self.robot_id == self.peer_id:
                raise ValueError("link endpoints must be different")
        elif self.peer_id is not None:
            raise ValueError("peer_id is only valid for link actions")
        if self.kind == ActionKind.TASK_ARRIVAL:
            if not isinstance(self.task, Task) or (
                self.task.status != TaskState.WAITING
                or self.task.attempt_count
                or self.task.version
                or self.task.updated_at is not None
                or self.task.created_at > self.at
            ):
                raise ValueError("arrival requires a fresh waiting task created by arrival time")
        elif self.task is not None:
            raise ValueError("task is only valid for arrival")
        if self.kind in {ActionKind.OBSTACLE_ADD, ActionKind.OBSTACLE_REMOVE}:
            if self.position is None:
                raise ValueError("obstacle action requires position")
            cell("action position", self.position)
        elif self.position is not None:
            raise ValueError("position is only valid for obstacle actions")
