from dataclasses import replace

import pytest

from robot_fleet.agents import can_transition, transition_robot
from robot_fleet.models import Robot, RobotState


@pytest.mark.parametrize("source", list(RobotState))
@pytest.mark.parametrize("target", list(RobotState))
def test_robot_state_matrix(source, target):
    has_task = source in {
        RobotState.MOVING,
        RobotState.WORKING,
        RobotState.WAITING,
        RobotState.OFFLINE,
    }
    robot = Robot("r", (0, 0), state=source, current_task="t" if has_task else None)
    allowed = {
        RobotState.IDLE: {
            RobotState.MOVING,
            RobotState.WAITING,
            RobotState.CHARGING,
            RobotState.FAILED,
            RobotState.OFFLINE,
        },
        RobotState.MOVING: set(RobotState),
        RobotState.WORKING: {
            RobotState.IDLE,
            RobotState.WORKING,
            RobotState.WAITING,
            RobotState.FAILED,
            RobotState.OFFLINE,
        },
        RobotState.WAITING: set(RobotState),
        RobotState.CHARGING: {
            RobotState.IDLE,
            RobotState.MOVING,
            RobotState.CHARGING,
            RobotState.FAILED,
            RobotState.OFFLINE,
        },
        RobotState.FAILED: {RobotState.FAILED, RobotState.IDLE},
        RobotState.OFFLINE: set(RobotState) - {RobotState.WORKING},
    }
    assert can_transition(source, target) == (target == source or target in allowed[source])
    valid = can_transition(source, target) and not (
        target == RobotState.WORKING and robot.current_task is None
    )
    kwargs = (
        {"recovery_battery": 50}
        if source == RobotState.FAILED and target == RobotState.IDLE
        else {}
    )
    if valid:
        transitioned = transition_robot(robot, target, **kwargs)
        assert transitioned.state == target
        assert robot.state == source
    else:
        with pytest.raises(ValueError):
            transition_robot(robot, target, **kwargs)


def test_failure_and_restoration_clear_stale_local_commitment():
    robot = Robot(
        "r",
        (0, 0),
        state=RobotState.MOVING,
        velocity=(1, 0),
        route=((1, 0), (2, 0)),
        current_task="t",
        battery=40,
    )
    failed = transition_robot(robot, RobotState.FAILED)
    assert failed.current_task is None and failed.route == ()
    assert failed.velocity == (0, 0)
    assert failed.battery == 40
    restored = transition_robot(failed, RobotState.IDLE, recovery_battery=50)
    assert restored.battery == 50 and restored.current_task is None
    assert robot.current_task == "t"


def test_waiting_and_offline_stop_velocity_without_erasing_route():
    robot = Robot(
        "r", (0, 0), state=RobotState.MOVING, velocity=(1, 0), current_task="t", route=((1, 0),)
    )
    for state in (RobotState.WAITING, RobotState.OFFLINE):
        result = transition_robot(robot, state)
        assert result.velocity == (0, 0)
        assert result.route == robot.route
        assert result.current_task == "t"


@pytest.mark.parametrize("battery", [None, 0, -1, 101, float("nan"), True])
def test_restore_requires_valid_explicit_energy(battery):
    failed = Robot("r", (0, 0), state=RobotState.FAILED, battery=0)
    with pytest.raises(ValueError):
        transition_robot(failed, RobotState.IDLE, recovery_battery=battery)


def test_invalid_target_and_recovery_injection():
    robot = Robot("r", (0, 0))
    with pytest.raises(ValueError):
        transition_robot(robot, "MOVING")
    with pytest.raises(ValueError):
        transition_robot(robot, RobotState.MOVING, recovery_battery=100)
    assert transition_robot(robot, RobotState.IDLE) is robot
    with pytest.raises(ValueError):
        replace(robot, state=RobotState.FAILED, current_task="stale")
