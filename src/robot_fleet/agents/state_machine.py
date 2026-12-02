"""Pure robot-state transitions, not an agent runtime or task allocator."""

from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType

from robot_fleet.models.robot import Robot, RobotState
from robot_fleet.models.validation import number

_ALLOWED: Mapping[RobotState, frozenset[RobotState]] = MappingProxyType(
    {
        RobotState.IDLE: frozenset(
            {
                RobotState.MOVING,
                RobotState.WAITING,
                RobotState.CHARGING,
                RobotState.FAILED,
                RobotState.OFFLINE,
            }
        ),
        RobotState.MOVING: frozenset(
            {
                RobotState.IDLE,
                RobotState.WORKING,
                RobotState.WAITING,
                RobotState.CHARGING,
                RobotState.FAILED,
                RobotState.OFFLINE,
            }
        ),
        RobotState.WORKING: frozenset(
            {RobotState.IDLE, RobotState.WAITING, RobotState.FAILED, RobotState.OFFLINE}
        ),
        RobotState.WAITING: frozenset(
            {
                RobotState.IDLE,
                RobotState.MOVING,
                RobotState.WORKING,
                RobotState.CHARGING,
                RobotState.FAILED,
                RobotState.OFFLINE,
            }
        ),
        RobotState.CHARGING: frozenset(
            {RobotState.IDLE, RobotState.MOVING, RobotState.FAILED, RobotState.OFFLINE}
        ),
        RobotState.FAILED: frozenset({RobotState.IDLE}),
        RobotState.OFFLINE: frozenset(
            {
                RobotState.IDLE,
                RobotState.MOVING,
                RobotState.WAITING,
                RobotState.CHARGING,
                RobotState.FAILED,
            }
        ),
    }
)


def can_transition(source: RobotState, target: RobotState) -> bool:
    return source == target or target in _ALLOWED[source]


def transition_robot(
    robot: Robot, target: RobotState, *, recovery_battery: float | None = None
) -> Robot:
    """Return a validated replacement, never mutating the previous snapshot.

    FAILED -> IDLE is explicit restoration and clears stale commitments. Other
    transitions do not imply ownership, charger arrival or connectivity checks;
    the robot actor enforces those guards. Setting IDLE/CHARGING clears the
    local commitment but does not modify task replicas or ownership grants.
    """
    if not isinstance(target, RobotState) or not can_transition(robot.state, target):
        raise ValueError(f"invalid robot transition {robot.state} -> {target}")
    restoring = robot.state == RobotState.FAILED and target == RobotState.IDLE
    if recovery_battery is not None and not restoring:
        raise ValueError("recovery_battery is allowed only during restoration")
    if restoring:
        if recovery_battery is None:
            raise ValueError("restoration requires an explicit recovery battery")
        number("recovery_battery", recovery_battery, positive=True)
        if recovery_battery > 100:
            raise ValueError("recovery_battery must be <= 100")
    if target == robot.state:
        return robot
    clear_commitment = target in {RobotState.IDLE, RobotState.CHARGING, RobotState.FAILED}
    return replace(
        robot,
        state=target,
        battery=robot.battery if recovery_battery is None else recovery_battery,
        velocity=robot.velocity if target == RobotState.MOVING else (0.0, 0.0),
        current_task=None if clear_commitment else robot.current_task,
        route=() if clear_commitment else robot.route,
    )
