"""Validated, immutable robot records; actor behavior is a separate layer."""

from dataclasses import dataclass
from enum import StrEnum

from robot_fleet.models.validation import Cell, Vector, cell, finite_number, identifier, number


class RobotState(StrEnum):
    IDLE = "IDLE"
    MOVING = "MOVING"
    WORKING = "WORKING"
    WAITING = "WAITING"
    CHARGING = "CHARGING"
    FAILED = "FAILED"
    OFFLINE = "OFFLINE"


class CommunicationStatus(StrEnum):
    CONNECTED = "CONNECTED"
    DISCONNECTED = "DISCONNECTED"


@dataclass(frozen=True, slots=True)
class Robot:
    """Robot state in cells, cells/second and battery percent.

    Construct a replacement record to update state. This keeps snapshots immutable
    and ensures validation also runs on updates. Routes exclude the current cell.
    """

    id: str
    position: Cell
    velocity: Vector = (0.0, 0.0)
    battery: float = 100.0
    state: RobotState = RobotState.IDLE
    current_task: str | None = None
    route: tuple[Cell, ...] = ()
    communication_status: CommunicationStatus = CommunicationStatus.CONNECTED
    travelled_distance: float = 0.0

    def __post_init__(self) -> None:
        identifier("robot ID", self.id)
        cell("position", self.position)
        number("battery", self.battery)
        if self.battery > 100:
            raise ValueError("battery must be <= 100")
        number("travelled_distance", self.travelled_distance)
        if not isinstance(self.state, RobotState):
            raise ValueError("state must be a RobotState")
        if not isinstance(self.communication_status, CommunicationStatus):
            raise ValueError("communication_status must be a CommunicationStatus")
        if self.current_task is not None:
            identifier("current_task", self.current_task)
        if not isinstance(self.velocity, tuple) or len(self.velocity) != 2:
            raise ValueError("velocity must be a two-component tuple")
        for component in self.velocity:
            finite_number("velocity component", component)
        if self.state != RobotState.MOVING and self.velocity != (0.0, 0.0):
            raise ValueError("only MOVING robots can have nonzero velocity")
        if self.state == RobotState.WORKING and self.current_task is None:
            raise ValueError("WORKING requires a current task")
        if self.state in {RobotState.IDLE, RobotState.CHARGING, RobotState.FAILED}:
            if self.current_task is not None:
                raise ValueError(f"{self.state} cannot retain a task commitment")
        if self.battery == 0 and self.state != RobotState.FAILED:
            raise ValueError("a depleted robot must be FAILED")
        if self.state == RobotState.FAILED and self.route:
            raise ValueError("FAILED robots cannot retain a route")
        if not isinstance(self.route, tuple):
            raise ValueError("route must be an immutable tuple")
        previous = self.position
        for waypoint in self.route:
            cell("waypoint", waypoint)
            if abs(previous[0] - waypoint[0]) + abs(previous[1] - waypoint[1]) != 1:
                raise ValueError("route must contain adjacent four-connected cells")
            previous = waypoint
