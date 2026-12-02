import csv
import json
from dataclasses import replace

import pytest

from robot_fleet.__main__ import main
from robot_fleet.gui.commands import Command, CommandKind, TaskInput
from robot_fleet.gui.service import SimulationService
from robot_fleet.models import Robot, RobotState, SimulationConfig, Task
from robot_fleet.models.events import DomainEvent, EventKind
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.metrics import summarize
from robot_fleet.simulation.scenarios import Scenario, save_scenario


def rows(directory, name):
    with (directory / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.fixture
def scenario():
    return Scenario(
        'Парний, "тест"',
        GridMap(5, 4),
        SimulationConfig(robot_speed=4),
        (Robot("r,1", (0, 0)),),
        (Task("t,1", (1, 0), service_duration=0.2),),
    )


def test_exact_state_intervals_and_physical_presence():
    trace = [
        (1, "MOVING", None),
        (3, "CHARGING", None),
        (4, "WAITING", "t"),
        (5, "MOVING", "t"),
        (8, "WORKING", "t"),
        (10, "OFFLINE", None),
        (12, "IDLE", None),
        (13, "FAILED", None),
    ]
    events = [
        DomainEvent("run", i, at, EventKind.ROBOT_STATE_CHANGED, "a", task, (("to", state),))
        for i, (at, state, task) in enumerate(trace)
    ]
    events += [
        DomainEvent("run", 8, 14, EventKind.ROBOT_RESTORED, "a"),
        DomainEvent("run", 9, 15, EventKind.ROBOT_STATE_CHANGED, "a", details=(("to", "FAILED"),)),
        DomainEvent("run", 10, 16, EventKind.ROBOT_REMOVED, "a"),
    ]
    robots = (Robot("a", (0, 0), state=RobotState.FAILED), Robot("b", (1, 0)))
    m = summarize(20, robots, (), {"a": 100, "b": 100}, tuple(events))
    a, b = m.robots
    assert dict(a.state_seconds) == {
        "IDLE": 3,
        "MOVING": 5,
        "WORKING": 2,
        "OFFLINE": 2,
        "CHARGING": 1,
        "WAITING": 1,
        "FAILED": 2,
    }
    assert (a.task_moving_seconds, a.observed_seconds, a.utilization) == (3, 16, 5 / 16)
    assert (b.observed_seconds, b.utilization) == (20, 0)
    assert m.fleet_utilization == 5 / 36


def test_paired_cli_replay_partial_and_complete_runs(tmp_path, scenario):
    path = tmp_path / "scenario.json"
    save_scenario(scenario, path)
    args = [
        "experiment",
        str(path),
        "--seeds",
        "5",
        "9",
        "--conditions",
        "baseline",
        "failure",
        "--failure-robot",
        "r,1",
        "--failure-at",
        "0.1",
        "--horizon",
        "10",
        "--output",
    ]
    dest = tmp_path / "batch"
    assert main([*args, str(dest)]) == 0
    runs = rows(dest, "runs.csv")
    assert [(r["condition"], r["seed"]) for r in runs] == [
        ("baseline", "5"),
        ("failure", "5"),
        ("baseline", "9"),
        ("failure", "9"),
    ]
    assert len({r["run_id"] for r in runs}) == 4
    for row in runs:
        assert row["scenario"] == scenario.name
        assert float(row["elapsed"]) == float(row["horizon_seconds"]) == 10
        metadata = json.loads((dest / row["metadata_file"]).read_text())
        effective = Scenario.from_dict(metadata["scenario"])
        assert effective.config.seed == int(row["seed"])
        assert effective.tasks == scenario.tasks and effective.robots == scenario.robots
        if row["condition"] == "failure":
            assert effective.scheduled_events == (
                ScheduledAction(0.1, ActionKind.ROBOT_FAILURE, "r,1"),
            )
            assert row["workload_makespan_seconds"] == row["last_completion_at"] == ""
        else:
            assert not effective.scheduled_events
            assert 0 < float(row["workload_makespan_seconds"]) < 10
    tasks = rows(dest, "tasks.csv")
    robots = rows(dest, "robots.csv")
    assert len(tasks) == len(robots) == 4
    for run, task, robot in zip(runs, tasks, robots, strict=True):
        assert run["run_id"] == task["run_id"] == robot["run_id"]
        assert task["task_id"] == "t,1" and robot["robot_id"] == "r,1"
        assert sum(
            float(robot[f"{state.lower()}_seconds"]) for state in RobotState
        ) == pytest.approx(10)
        if task["censored"] == "1":
            assert task["completed_at"] == task["completion_seconds"] == task["assigned_at"] == ""
            assert task["attempts"] == "0" and float(task["waiting_seconds"]) == 10
        else:
            assert float(task["completion_seconds"]) == float(task["completed_at"]) - float(
                task["created_at"]
            )
            assert float(task["started_at"]) >= float(task["assigned_at"]) >= 0
            assert task["attempts"] == "1"
    baseline, failed = rows(dest, "summary.csv")
    assert baseline["runs"] == baseline["workload_makespan_seconds_n"] == "2"
    assert float(baseline["workload_makespan_seconds_sd"]) == 0
    assert failed["tasks_censored"] == "2" and failed["tasks_failed"] == "0"
    assert failed["workload_makespan_seconds_n"] == "0"
    assert failed["workload_makespan_seconds_mean"] == failed["workload_makespan_seconds_sd"] == ""
    replay = tmp_path / "replay"
    assert main([*args, str(replay)]) == 0
    for file in dest.rglob("*"):
        if file.is_file():
            assert file.read_bytes() == (replay / file.relative_to(dest)).read_bytes()


def test_partial_workload_and_arrivals_after_horizon(tmp_path, scenario):
    path = tmp_path / "scenario.json"
    scenario = replace(
        scenario,
        scheduled_events=(
            ScheduledAction(
                3,
                ActionKind.TASK_ARRIVAL,
                task=Task("long", (3, 2), created_at=3, service_duration=99),
            ),
            ScheduledAction(20, ActionKind.TASK_ARRIVAL, task=Task("later", (2, 0), created_at=20)),
        ),
    )
    save_scenario(scenario, path)
    dest = tmp_path / "csv"
    assert main(["simulate", str(path), "--max-time", "8", "--csv-dir", str(dest)]) == 1
    (run,) = rows(dest, "runs.csv")
    assert run["workload_makespan_seconds"] == "" and float(run["last_completion_at"]) > 0
    assert run["tasks_censored"] == run["tasks_not_arrived"] == "1"
    assert run["tasks_planned"] == "3" and run["tasks_total"] == "2"
    assert [row["task_id"] for row in rows(dest, "tasks.csv")] == ["long", "t,1"]


@pytest.mark.parametrize(
    "extra",
    [
        ["--seeds", "1", "1"],
        ["--max-steps", "1"],
        ["--horizon", "0.15"],
        ["--conditions", "failure"],
        ["--failure-at", "1"],
        ["--horizon", "nan"],
        ["--conditions", "failure", "--failure-robot", "r,1", "--failure-at", "9"],
    ],
)
def test_invalid_batch_creates_no_output(tmp_path, scenario, extra):
    path, output = tmp_path / "s.json", tmp_path / "out"
    save_scenario(scenario, path)
    with pytest.raises(SystemExit) as stopped:
        main(
            [
                "experiment",
                str(path),
                "--seeds",
                "1",
                "--horizon",
                "2",
                "--output",
                str(output),
                *extra,
            ]
        )
    assert stopped.value.code == 2 and not output.exists()


@pytest.mark.asyncio
async def test_gui_export_tracks_new_run_roster_and_runtime_inputs(tmp_path, scenario):
    service = SimulationService()
    path = tmp_path / "s.json"
    try:
        for i in range(2):
            save_scenario(scenario, path)
            await service.apply(Command(CommandKind.LOAD, path=path))
            await service.apply(Command(CommandKind.ADD_TASK, task=TaskInput((4, 2))))
            output = tmp_path / str(i)
            output.mkdir()
            await service.apply(Command(CommandKind.EXPORT_CSV, path=output))
            (run,) = rows(output, "runs.csv")
            assert run["tasks_planned"] == run["tasks_censored"] == "2"
            assert run["fleet_utilization"] == ""
            assert all(row["utilization"] == "" for row in rows(output, "robots.csv"))
            assert [r["robot_id"] for r in rows(output, "robots.csv")] == [
                r.id for r in scenario.robots
            ]
            metadata = json.loads((output / run["metadata_file"]).read_text())
            assert metadata["commands"][0]["task"]["id"] == "gui-task-001"
            with pytest.raises(ValueError, match="new or empty"):
                await service.apply(Command(CommandKind.EXPORT_CSV, path=output))
            scenario = replace(scenario, robots=(Robot("b", (2, 3)), Robot("a", (3, 3))))
    finally:
        await service.close()


def test_requeued_and_terminal_failure_task_observations():
    failed = Task("failed", (2, 0)).assign("r", 1).requeue(2).fail(5)
    active = Task("active", (3, 0)).assign("r", 2)
    events = tuple(
        DomainEvent("s", i, at, kind, "r", tid)
        for i, (at, kind, tid) in enumerate(
            [
                (1, EventKind.TASK_ASSIGNED, "failed"),
                (2, EventKind.TASK_REQUEUED, "failed"),
                (2, EventKind.TASK_ASSIGNED, "active"),
                (4, EventKind.REPLAN_FAILED, "active"),
                (5, EventKind.TASK_FAILED, "failed"),
            ]
        )
    )
    result = summarize(8, (Robot("r", (0, 0)),), (failed, active), {"r": 100}, events)
    terminal, censored = result.tasks
    assert terminal.waiting_seconds == 4 and terminal.attempts == 1 and not terminal.censored
    assert censored.waiting_seconds == 2 and censored.censored
    assert terminal.completion_seconds is None and censored.completion_seconds is None
    assert result.replans == result.failed_tasks == 1


def test_no_tasks_and_preset_fault_metadata(tmp_path, scenario):
    path = tmp_path / "s.json"
    save_scenario(replace(scenario, tasks=()), path)
    output = tmp_path / "tables"
    assert (
        main(
            [
                "experiment",
                str(path),
                "--conditions",
                "latency",
                "loss",
                "--horizon",
                "0.1",
                "--seeds",
                "0",
                "--output",
                str(output),
            ]
        )
        == 0
    )
    latency, loss = rows(output, "runs.csv")
    assert (float(latency["latency_seconds"]), float(latency["jitter_seconds"])) == (0.5, 0.1)
    assert float(loss["packet_loss"]) == 0.2 and float(loss["latency_seconds"]) == 0
    assert not rows(output, "tasks.csv")
    for row in rows(output, "summary.csv"):
        assert row["task_completion_rate"] == row["workload_makespan_seconds_mean"] == ""
        assert row["average_waiting_time_n"] == "0" and row["fleet_utilization_sd"] == ""


def test_failed_experiment_does_not_publish_partial_tables(tmp_path, scenario):
    path = tmp_path / "s.json"
    save_scenario(
        replace(
            scenario,
            scheduled_events=(ScheduledAction(0.2, ActionKind.OBSTACLE_ADD, position=(0, 0)),),
        ),
        path,
    )
    output = tmp_path / "batch"
    output.mkdir()
    with pytest.raises(SystemExit) as failure:
        main(["experiment", str(path), "--horizon", "1", "--seeds", "1", "--output", str(output)])
    assert failure.value.code == 2 and list(output.iterdir()) == []
