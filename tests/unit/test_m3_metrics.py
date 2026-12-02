import json

import pytest

from robot_fleet.models import Robot, RobotState, Task
from robot_fleet.models.events import DomainEvent, EventKind
from robot_fleet.simulation.metrics import summarize


def test_exact_metrics_include_cumulative_recovery_waiting_and_censored_work():
    completed = (
        Task("done", (2, 2), service_duration=2)
        .assign("r1", 2)
        .start(3)
        .requeue(4)
        .assign("r2", 7)
        .start(8)
        .complete(10)
    )
    pending = Task("pending", (3, 3), created_at=1)
    robots = (
        Robot("r1", (0, 0), battery=95, state=RobotState.FAILED, travelled_distance=2),
        Robot("r2", (2, 2), battery=96, travelled_distance=3),
    )
    entries = [
        (2, EventKind.TASK_ASSIGNED, "r1", "done", ()),
        (3, EventKind.LEASE_RENEWED, "r1", "done", (("epoch", 3),)),
        (3, EventKind.LEASE_RENEWED, "r2", "done", (("epoch", 3),)),
        (4, EventKind.ROBOT_FAILED, "r1", "done", ()),
        (4, EventKind.TASK_REQUEUED, "r1", "done", ()),
        (4, EventKind.LEASE_EXPIRED, "r1", "done", ()),
        (7, EventKind.TASK_ASSIGNED, "r2", "done", ()),
        (10, EventKind.TASK_COMPLETED, "r2", "done", ()),
        (10, EventKind.TASK_COMPLETED, "r2", "done", ()),
        (10, EventKind.MESSAGE_SENT, None, None, (("component", "network"),)),
        (10, EventKind.MESSAGE_DELIVERED, None, None, (("component", "network"),)),
        (10, EventKind.MESSAGE_DROPPED, None, None, (("component", "network"),)),
        (10, EventKind.MESSAGE_REJECTED, None, None, (("component", "network"),)),
        (10, EventKind.MESSAGE_REJECTED, "r1", None, (("component", "protocol:r1"),)),
    ]
    events = tuple(
        DomainEvent("fixture", index, at, kind, robot, task, details)
        for index, (at, kind, robot, task, details) in enumerate(entries)
    )
    result = summarize(12, robots, (completed, pending), {"r1": 100, "r2": 100}, events)
    assert result.completed == 1 and result.waiting == 1 and result.failed_tasks == 0
    assert result.failed_robots == 1
    assert result.total_distance == 5
    assert result.total_energy_consumed == 9
    assert result.average_waiting_time == 8  # ((2 + (7 - 4)) + (12 - 1)) / 2
    assert result.average_completion_time == result.makespan == 10
    assert result.reassignments == 1 and result.lease_renewals == 1
    assert result.lease_expirations == 1
    assert result.messages_sent == result.messages_delivered == result.messages_dropped == 1
    assert result.messages_rejected == result.protocol_rejections == 1
    assert result.robots[1].completed_tasks == 1
    assert result.recoveries[0].delay == 3
    assert result.recoveries[0].new_robot == "r2"
    assert json.loads(json.dumps(result.to_dict(), allow_nan=False))["completed"] == 1


@pytest.mark.parametrize("elapsed", [0, 10, 100])
def test_no_samples_have_null_averages_not_fabricated_zero(elapsed):
    result = summarize(elapsed, (), (), {}, ())
    assert result.average_waiting_time is None
    assert result.average_completion_time is None
    assert result.makespan is None
    assert result.total_distance == result.total_energy_consumed == 0


def test_waiting_only_tasks_are_measured_and_right_censored():
    result = summarize(10, (), (Task("pending", (0, 0), created_at=3),), {}, ())
    assert result.waiting == 1 and result.completed == 0
    assert result.average_waiting_time == 7
    assert result.average_completion_time is None
