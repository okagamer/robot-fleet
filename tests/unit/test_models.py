from dataclasses import FrozenInstanceError, replace

import pytest

from robot_fleet.models import (
    CommunicationStatus,
    DomainEvent,
    EventKind,
    Robot,
    RobotState,
    Task,
    TaskState,
)


@pytest.mark.parametrize("value", [-1, 101, float("inf"), float("nan"), True, "50", 10**400])
def test_invalid_battery(value):
    with pytest.raises(ValueError):
        Robot("r1", (0, 0), battery=value)


@pytest.mark.parametrize("value", ["", " r1", "r1 ", None, 1])
def test_invalid_ids(value):
    with pytest.raises(ValueError):
        Robot(value, (0, 0))
    with pytest.raises(ValueError):
        Task(value, (0, 0))


@pytest.mark.parametrize("position", [(-1, 0), (True, 0), (0.5, 0), [0, 0], (0,), "xy"])
def test_invalid_cell(position):
    with pytest.raises(ValueError):
        Robot("r1", position)


def test_robot_fields_and_immutability():
    robot = Robot("r1", (0, 0))
    assert robot.state == RobotState.IDLE
    assert robot.communication_status == CommunicationStatus.CONNECTED
    assert robot.current_task is None
    assert robot.velocity == (0.0, 0.0)
    with pytest.raises(FrozenInstanceError):
        robot.battery = 50
    assert replace(robot, battery=50).battery == 50
    assert robot.battery == 100
    with pytest.raises(ValueError):
        replace(robot, battery=-1)


def test_route_validation():
    robot = Robot("r", (0, 0), route=((1, 0), (1, 1)))
    assert robot.route[-1] == (1, 1)
    for route in ([(1, 0)], ((1, 1),), ((0, 0),), ((2, 0),)):
        with pytest.raises(ValueError):
            replace(robot, route=route)


@pytest.mark.parametrize(
    "fields",
    [
        {"velocity": (1.0, 0.0)},
        {"velocity": (float("nan"), 0.0)},
        {"velocity": [0, 0]},
        {"velocity": (True, 0)},
        {"state": RobotState.MOVING, "velocity": (10**400, 0)},
        {"state": "IDLE"},
        {"state": RobotState.WORKING},
        {"current_task": "t"},
        {"communication_status": "CONNECTED"},
        {"travelled_distance": -1},
        {"battery": 0},
        {"state": RobotState.FAILED, "route": ((1, 0),)},
    ],
)
def test_invalid_robot_combinations(fields):
    with pytest.raises(ValueError):
        Robot("r", (0, 0), **fields)


def test_task_lifecycle_and_versions():
    waiting = Task("t", (2, 1), priority=3, created_at=2)
    assigned = waiting.assign("r", 3)
    started = assigned.start(4)
    completed = started.complete(9)
    assert waiting.status == TaskState.WAITING
    assert completed.status == TaskState.COMPLETED
    assert completed.assigned_robot == "r"
    assert (
        completed.created_at,
        completed.assigned_at,
        completed.started_at,
        completed.completed_at,
        completed.last_updated_at,
    ) == (2, 3, 4, 9, 9)
    assert completed.version == 3
    assert completed.attempt_count == 1
    assert completed.priority == 3
    with pytest.raises(FrozenInstanceError):
        waiting.priority = 0


@pytest.mark.parametrize("started", [False, True])
def test_requeue_preserves_task_and_attempt_history(started):
    task = Task("t", (0, 0)).assign("r1", 1)
    if started:
        task = task.start(2)
    retry = task.requeue(3)
    assert retry.status == TaskState.WAITING
    assert retry.assigned_robot is None
    assert retry.assigned_at is retry.started_at is retry.completed_at is None
    assert retry.attempt_count == 1
    assert retry.created_at == 0
    assert retry.last_updated_at == 3
    again = retry.assign("r2", 4)
    assert again.attempt_count == 2
    assert again.assigned_robot == "r2"


def task_in_state(state):
    task = Task("t", (0, 0), created_at=1)
    if state == TaskState.FAILED:
        return task.fail(2)
    if state == TaskState.WAITING:
        return task
    task = task.assign("r", 2)
    if state == TaskState.ASSIGNED:
        return task
    task = task.start(3)
    return task.complete(4) if state == TaskState.COMPLETED else task


@pytest.mark.parametrize("state", list(TaskState))
@pytest.mark.parametrize(
    "action,allowed",
    [
        ("assign", {TaskState.WAITING}),
        ("start", {TaskState.ASSIGNED}),
        ("complete", {TaskState.IN_PROGRESS}),
        ("requeue", {TaskState.ASSIGNED, TaskState.IN_PROGRESS}),
        ("fail", {TaskState.WAITING, TaskState.ASSIGNED, TaskState.IN_PROGRESS}),
    ],
)
def test_task_transition_matrix(state, action, allowed):
    task = task_in_state(state)
    method = getattr(task, action)
    arguments = ("r2", 10) if action == "assign" else (10,)
    if state in allowed:
        assert method(*arguments).version == task.version + 1
    else:
        with pytest.raises(ValueError, match="invalid task transition"):
            method(*arguments)


@pytest.mark.parametrize("at", [-1, 1.9, float("inf"), float("nan"), True])
def test_task_transition_time_validation(at):
    with pytest.raises(ValueError):
        Task("t", (0, 0), created_at=2).assign("r", at)


def test_retry_time_cannot_go_backwards():
    task = Task("t", (0, 0)).assign("r", 2).requeue(5)
    with pytest.raises(ValueError, match="backwards"):
        task.assign("r2", 4)


def test_direct_record_without_update_timestamp_cannot_lose_time_history():
    assigned = Task(
        "t",
        (0, 0),
        status=TaskState.ASSIGNED,
        assigned_robot="r",
        assigned_at=5,
        attempt_count=1,
    )
    assert assigned.last_updated_at == 5
    with pytest.raises(ValueError, match="backwards"):
        assigned.requeue(4)
    started = replace(assigned, status=TaskState.IN_PROGRESS, started_at=7)
    assert started.last_updated_at == 7
    with pytest.raises(ValueError, match="backwards"):
        started.requeue(6)


@pytest.mark.parametrize(
    "fields",
    [
        {"priority": -1},
        {"priority": True},
        {"service_duration": 0},
        {"status": "WAITING"},
        {"assigned_robot": "r"},
        {"started_at": 1},
        {"completed_at": 1},
        {"updated_at": -1},
        {"attempt_count": -1},
        {"version": True},
        {"created_at": 2, "updated_at": 1},
        {"status": TaskState.ASSIGNED, "assigned_robot": "r", "assigned_at": 1},
        {"status": TaskState.COMPLETED},
        {"status": TaskState.FAILED, "assigned_robot": "r"},
        {"status": TaskState.FAILED, "assigned_at": 1},
        {"status": TaskState.FAILED, "assigned_robot": "r", "assigned_at": 1},
        {"created_at": 10**400},
    ],
)
def test_malformed_task_records(fields):
    with pytest.raises(ValueError):
        Task("t", (0, 0), **fields)


def test_event_envelope_is_immutable_and_validated():
    event = DomainEvent(
        "run-1",
        0,
        0.1,
        EventKind.ROBOT_MOVED,
        robot_id="r",
        details=(("distance", 1), ("accepted", True)),
    )
    assert dict(event.details) == {"distance": 1, "accepted": True}
    with pytest.raises(FrozenInstanceError):
        event.sequence = 1
    for fields in (
        {"timestamp": float("nan")},
        {"sequence": -1},
        {"kind": "ROBOT_MOVED"},
        {"details": (("x", 1), ("x", 2))},
        {"details": (("x", float("inf")),)},
        {"details": (("x", []),)},
        {"details": [("x", 1)]},
        {"details": (("x",),)},
        {"robot_id": ""},
    ):
        with pytest.raises(ValueError):
            replace(event, **fields)
