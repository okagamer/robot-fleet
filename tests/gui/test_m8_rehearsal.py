"""Rehearse the presentation on the packaged scenario through the Qt command boundary."""

import csv
import json

import pytest

pytest.importorskip("PySide6")

from robot_fleet.gui.commands import Command, CommandKind
from robot_fleet.gui.models import GuiState
from robot_fleet.models import RobotState

pytestmark = pytest.mark.gui


def test_demo_failure_reassignment_completion_export_and_reset(window, wait, tmp_path):
    window.load_demo()
    wait(lambda: window.frame is not None and window.frame.state == GuiState.READY)
    initial = window.frame.snapshot
    # Step from pause so the fault is applied while the robot is still en route.
    for tick in range(1, 30):
        window.controls.step.click()
        wait(lambda t=tick: window.frame.snapshot.ticks == t)
        owner = next(
            (
                r
                for r in window.frame.snapshot.robots
                if r.state == RobotState.MOVING and r.current_task
            ),
            None,
        )
        if owner is not None:
            break
    assert owner is not None
    window.select_entity("robot", owner.id)
    window.fail_button.click()
    wait(lambda: window.frame.metrics.failed_robots == 1)
    window.controls.speed.setCurrentIndex(window.controls.speed.findData(10))
    window.controls.start.click()
    wait(lambda: len(window.frame.metrics.recoveries) >= 1, timeout=15)
    recovery = window.frame.metrics.recoveries[0]
    assert recovery.failed_robot == owner.id and recovery.task_id == owner.current_task
    assert recovery.new_robot != owner.id and recovery.delay > 0
    window.restore_button.click()
    wait(lambda: window.frame.metrics.failed_robots == 0)
    wait(lambda: window.frame.state == GuiState.COMPLETED, timeout=30)
    assert window.frame.metrics.completed == 8 and window.frame.metrics.charging_sessions >= 1

    out = tmp_path / "csv"
    window.send(Command(CommandKind.EXPORT_CSV, path=out))
    wait(lambda: (out / "runs.csv").is_file())
    with (out / "runs.csv").open(newline="", encoding="utf-8") as handle:
        (run,) = csv.DictReader(handle)
    assert run["status"] == "COMPLETED" and run["tasks_censored"] == "0"
    metadata = json.loads((out / run["metadata_file"]).read_text())
    assert metadata["recoveries"][0]["new_robot"] == recovery.new_robot
    window.controls.reset.click()
    wait(
        lambda: (
            window.frame.state == GuiState.READY and window.frame.snapshot.run_id != initial.run_id
        )
    )
    reset = window.frame.snapshot
    assert reset.time == 0 and reset.robots == initial.robots and reset.tasks == initial.tasks
    assert not window.frame.metrics.recoveries and window.frame.metrics.completed == 0
