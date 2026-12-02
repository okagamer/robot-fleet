import json
import subprocess
import sys

import pytest

from robot_fleet.models import Robot, SimulationConfig, Task
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.scenarios import Scenario, save_scenario


@pytest.fixture
def cli_scenario(tmp_path):
    path = tmp_path / "scenario.json"
    save_scenario(
        Scenario(
            "cli",
            GridMap(5, 4),
            SimulationConfig(robot_speed=4),
            (Robot("r1", (0, 0)),),
            (Task("t", (2, 0), service_duration=0.2),),
        ),
        path,
    )
    return path


def command(*args):
    return subprocess.run(
        [sys.executable, "-m", "robot_fleet", *map(str, args)],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_simulation_cli_exports_summary_events_and_snapshot(cli_scenario, tmp_path):
    output, events, snapshot = (
        tmp_path / name for name in ("summary.json", "events.json", "snapshot.json")
    )
    result = command(
        "simulate",
        cli_scenario,
        "--until-complete",
        "--max-time",
        20,
        "--output",
        output,
        "--events",
        events,
        "--snapshot",
        snapshot,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report == json.loads(output.read_text())
    assert report["status"] == "COMPLETED" and report["metrics"]["completed"] == 1
    assert json.loads(snapshot.read_text())["robots"][0]["position"] == [2, 0]
    assert any(event["kind"] == "TASK_COMPLETED" for event in json.loads(events.read_text()))


def test_exact_step_cli_applies_fault_and_seed_overrides(cli_scenario):
    result = command(
        "simulate",
        cli_scenario,
        "--steps",
        3,
        "--seed",
        42,
        "--latency",
        0.2,
        "--packet-loss",
        0.2,
        "--failure-at",
        0.1,
        "--failure-robot",
        "r1",
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "STEP_LIMIT" and report["steps"] == 3
    assert report["metrics"]["elapsed"] == 0.3
    assert report["metrics"]["failed_robots"] == 1
    assert report["config"]["seed"] == 42
    assert report["config"]["communication"]["latency"] == 0.2


def test_bounded_cli_does_not_claim_completion(cli_scenario):
    result = command("simulate", cli_scenario, "--max-time", 1)
    assert result.returncode == 1
    assert json.loads(result.stdout)["status"] == "TIME_LIMIT"
    assert json.loads(result.stdout)["metrics"]["completed"] == 0


@pytest.mark.parametrize(
    "args",
    [
        ("--packet-loss", "1.1"),
        ("--packet-loss", "nan"),
        ("--latency", "-1"),
        ("--max-time", "0"),
        ("--max-time", "inf"),
        ("--max-steps", "0"),
        ("--steps", "0"),
        ("--steps", "-1"),
        ("--steps", "1", "--until-complete"),
        ("--failure-at", "1"),
        ("--failure-robot", "r1"),
        ("--failure-at", "1", "--failure-robot", "unknown"),
        ("--failure-at", "nan", "--failure-robot", "r1"),
    ],
)
def test_invalid_cli_parameters_fail_clearly(cli_scenario, args):
    result = command("simulate", cli_scenario, *args)
    assert result.returncode == 2
    assert "error:" in result.stderr


def test_existing_validation_accepts_scheduled_events():
    result = command("validate", "examples/scenarios/m3_failure_demo.json")
    assert result.returncode == 0
    assert json.loads(result.stdout)["robots"] == 5
