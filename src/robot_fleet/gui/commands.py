"""Immutable, Qt-independent application commands; domain constructors validate values."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from robot_fleet.models import Task
from robot_fleet.models.validation import Cell, cell, identifier, number


class CommandKind(StrEnum):
    LOAD = "LOAD"
    START = "START"
    PAUSE = "PAUSE"
    STEP = "STEP"
    RESET = "RESET"
    SPEED = "SPEED"
    MAINTENANCE = "MAINTENANCE"
    FAIL = "FAIL"
    RESTORE = "RESTORE"
    DISCONNECT = "DISCONNECT"
    RECONNECT = "RECONNECT"
    ADD_TASK = "ADD_TASK"
    ADD_OBSTACLE = "ADD_OBSTACLE"
    REMOVE_OBSTACLE = "REMOVE_OBSTACLE"
    EXPORT = "EXPORT"
    EXPORT_CSV = "EXPORT_CSV"


@dataclass(frozen=True, slots=True)
class TaskInput:
    position: Cell
    priority: int = 0
    service_duration: float = 5.0
    task_id: str | None = None

    def __post_init__(self) -> None:
        Task(
            self.task_id or "generated",
            self.position,
            priority=self.priority,
            service_duration=self.service_duration,
        )
        if self.task_id is not None:
            identifier("task_id", self.task_id)


@dataclass(frozen=True, slots=True)
class Command:
    kind: CommandKind
    path: Path | None = None
    robot_id: str | None = None
    task: TaskInput | None = None
    position: Cell | None = None
    speed: float | None = None
    collision_safe: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CommandKind) or not isinstance(self.collision_safe, bool):
            raise ValueError("invalid command kind/profile")
        fields = {
            name
            for name in ("path", "robot_id", "task", "position", "speed")
            if getattr(self, name) is not None
        }
        expected = {
            CommandKind.LOAD: {"path"},
            CommandKind.EXPORT: {"path"},
            CommandKind.EXPORT_CSV: {"path"},
            CommandKind.MAINTENANCE: {"robot_id"},
            CommandKind.FAIL: {"robot_id"},
            CommandKind.RESTORE: {"robot_id"},
            CommandKind.DISCONNECT: {"robot_id"},
            CommandKind.RECONNECT: {"robot_id"},
            CommandKind.ADD_TASK: {"task"},
            CommandKind.ADD_OBSTACLE: {"position"},
            CommandKind.REMOVE_OBSTACLE: {"position"},
            CommandKind.SPEED: {"speed"},
        }.get(self.kind, set())
        if fields != expected or (self.collision_safe and self.kind != CommandKind.LOAD):
            raise ValueError("command has missing/unrelated fields")
        if self.path is not None and not isinstance(self.path, Path):
            raise ValueError("path must be Path")
        if self.robot_id is not None:
            identifier("robot_id", self.robot_id)
        if self.task is not None and not isinstance(self.task, TaskInput):
            raise ValueError("task must be TaskInput")
        if self.position is not None:
            cell("position", self.position)
        if self.speed is not None:
            number("speed", self.speed, positive=True)
