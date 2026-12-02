"""Pure, configurable Contract Net cost policy; no agent or GUI dependencies."""

from dataclasses import dataclass
from math import isfinite

from robot_fleet.models import CommunicationStatus, Robot, RobotState, SimulationConfig, Task
from robot_fleet.models.validation import Cell, cell, identifier, integer, number
from robot_fleet.navigation import astar
from robot_fleet.navigation.grid import GridMap


@dataclass(frozen=True, slots=True)
class BidEstimate:
    cost: float
    distance: int
    energy: float
    workload: float
    route: tuple[Cell, ...]

    def __post_init__(self) -> None:
        for name in ("cost", "energy", "workload"):
            number(name, getattr(self, name))
        integer("distance", self.distance)
        if not isinstance(self.route, tuple) or len(self.route) != self.distance:
            raise ValueError("bid distance must match immutable route")
        for position in self.route:
            cell("bid waypoint", position)
        if any(
            abs(a[0] - b[0]) + abs(a[1] - b[1]) != 1
            for a, b in zip(self.route, self.route[1:], strict=False)
        ):
            raise ValueError("bid route must be four-connected")


def estimate_bid(
    grid: GridMap,
    robot: Robot,
    task: Task,
    config: SimulationConfig,
    *,
    workload: float = 0.0,
    minimum_battery: float | None = None,
) -> BidEstimate | None:
    """Return a feasible A* estimate, or None for unavailable/unreachable robots.

    Energy includes travel, service and a bid/grant idle allowance. The battery
    deficit penalizes depleted robots even when their route is short. The actor
    uses a single-task admission policy; this function also supports queued work.
    """
    number("workload", workload)
    if minimum_battery is not None:
        number("minimum_battery", minimum_battery)
    battery_low = (
        robot.battery <= config.energy.low_battery_percent
        if minimum_battery is None
        else robot.battery < minimum_battery
    )
    if (
        robot.state in {RobotState.FAILED, RobotState.OFFLINE, RobotState.CHARGING}
        or robot.communication_status != CommunicationStatus.CONNECTED
        or battery_low
        or not grid.is_walkable(robot.position)
        or not grid.is_walkable(task.position)
    ):
        return None
    path = astar(grid, robot.position, task.position)
    if path is None:
        return None
    distance = len(path) - 1
    energy = (
        distance * config.energy.movement_per_cell
        + task.service_duration * config.energy.working_per_second
        + (
            distance / config.robot_speed
            + task.service_duration
            + config.auction.bid_window
            + config.auction.grant_timeout
        )
        * config.energy.idle_per_second
    )
    if robot.battery - energy < config.energy.reserve_percent:
        return None
    weights = config.auction.weights
    cost = (
        weights.distance * distance
        + weights.energy * (100 - robot.battery + energy)
        + weights.workload * workload
    )
    return BidEstimate(cost, distance, energy, workload, path[1:]) if isfinite(cost) else None


def choose_winner(bids: dict[str, float]) -> str | None:
    """Stable minimum cost, then lexicographic robot ID; never random."""
    for robot_id, cost in bids.items():
        identifier("bidder", robot_id)
        number("bid cost", cost)
    return min(bids, key=lambda robot_id: (bids[robot_id], robot_id)) if bids else None


def effective_priority(task: Task, now: float, aging_interval: float) -> int:
    """Age waiting work by one priority point per interval, avoiding starvation."""
    number("now", now)
    number("aging_interval", aging_interval, positive=True)
    if now < task.created_at:
        raise ValueError("cannot age a task before creation")
    return task.priority + int((now - task.created_at) / aging_interval)
