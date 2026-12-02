import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from robot_fleet.models import RobotState
from robot_fleet.simulation import Scenario, load_scenario, save_scenario

DEMO = Path(__file__).resolve().parents[2] / "examples/scenarios/demo.json"


@pytest.fixture
def document():
    return json.loads(DEMO.read_text(encoding="utf-8"))


def test_demo_and_complete_round_trip(tmp_path):
    scenario = load_scenario(DEMO)
    assert len(scenario.robots) == len(scenario.tasks) == 3
    assert scenario.config.seed == 42
    path = tmp_path / "roundtrip.json"
    save_scenario(scenario, path)
    assert load_scenario(path) == scenario
    assert json.loads(path.read_text())["config"]["energy"]["reserve_percent"] == 15
    first = path.read_bytes()
    save_scenario(scenario, path)
    assert path.read_bytes() == first


def test_id_order_is_canonical(document):
    first = Scenario.from_dict(document)
    document["robots"].reverse()
    document["tasks"].reverse()
    assert Scenario.from_dict(document) == first


@pytest.mark.parametrize(
    "path,value",
    [
        (("format_version",), 2),
        (("format_version",), True),
        (("name",), ""),
        (("grid", "width"), 0),
        (("grid", "height"), "8"),
        (("grid", "obstacles"), [[5, 0], [5, 0]]),
        (("grid", "chargers"), [[5, 0]]),
        (("robots", 0, "position"), [12, 0]),
        (("robots", 0, "position"), [5, 0]),
        (("robots", 0, "position"), [1.5, 0]),
        (("robots", 0, "position"), [True, 0]),
        (("robots", 0, "position"), [0]),
        (("robots", 0, "battery"), 0),
        (("robots", 0, "battery"), float("nan")),
        (("robots", 0, "id"), "r2"),
        (("robots", 0, "position"), [1, 3]),
        (("tasks", 0, "id"), "t2"),
        (("tasks", 0, "position"), [10, 4]),
        (("tasks", 0, "position"), [0, 0]),
        (("tasks", 0, "position"), [1, 1]),
        (("tasks", 0, "created_at"), 5),
        (("tasks", 0, "service_duration"), 0),
        (("robots",), {}),
        (("config",), None),
        (("config", "energy"), []),
        (("config", "speed"), "fast"),
        (("config", "communication"), {"packet_loss": 2}),
        (("config", "auction"), {"weights": {"distance": -1}}),
    ],
)
def test_invalid_scenario_fields(document, path, value):
    parent = document
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = value
    with pytest.raises(ValueError):
        Scenario.from_dict(document)


@pytest.mark.parametrize(
    "path",
    [
        (),
        ("grid",),
        ("config",),
        ("robots", 0),
        ("tasks", 0),
    ],
)
def test_unknown_fields_rejected(document, path):
    parent = document
    for key in path:
        parent = parent[key]
    parent["typo"] = 1
    with pytest.raises(ValueError, match="unknown"):
        Scenario.from_dict(document)


@pytest.mark.parametrize(
    "path,key",
    [
        ((), "format_version"),
        ((), "name"),
        ((), "grid"),
        (("grid",), "width"),
        (("grid",), "height"),
        (("robots", 0), "id"),
        (("robots", 0), "position"),
        (("tasks", 0), "id"),
        (("tasks", 0), "position"),
    ],
)
def test_missing_required_fields(document, path, key):
    parent = document
    for part in path:
        parent = parent[part]
    del parent[key]
    with pytest.raises(ValueError, match="missing"):
        Scenario.from_dict(document)


def test_defaults_empty_fleet_and_custom_nested_config():
    scenario = Scenario.from_dict(
        {
            "format_version": 1,
            "name": "empty",
            "grid": {"width": 3, "height": 3},
            "config": {
                "default_service_duration": 7,
                "communication": {"latency": 0.5, "jitter": 0.1, "packet_loss": 0.2},
                "auction": {"weights": {"distance": 2, "workload": 0.5}},
            },
            "tasks": [{"id": "t", "position": [2, 2]}],
        }
    )
    assert scenario.robots == ()
    assert scenario.tasks[0].service_duration == 7
    assert scenario.config.auction.weights.workload == 0.5
    assert scenario.config.communication.packet_loss == 0.2
    assert Scenario.from_dict(scenario.to_dict()) == scenario


def test_robots_may_start_on_chargers_and_unreachable_tasks_are_valid(document):
    document["robots"][0]["position"] = [0, 0]
    document["grid"]["obstacles"] = [[5, y] for y in range(8)]
    assert len(Scenario.from_dict(document).tasks) == 3


def test_reject_runtime_snapshot_as_initial_scenario(document):
    scenario = Scenario.from_dict(document)
    moving = replace(scenario.robots[0], state=RobotState.MOVING)
    with pytest.raises(ValueError, match="fresh idle"):
        replace(scenario, robots=(moving,) + scenario.robots[1:])
    assigned = scenario.tasks[0].assign("r1", 1)
    with pytest.raises(ValueError, match="fresh waiting"):
        replace(scenario, tasks=(assigned,) + scenario.tasks[1:])
    with pytest.raises(ValueError, match="tuple"):
        replace(scenario, robots=list(scenario.robots))
    with pytest.raises(ValueError, match="revision-zero"):
        replace(scenario, grid=scenario.grid.add_obstacle((2, 2)))
    touched = replace(scenario.tasks[0], updated_at=0)
    with pytest.raises(ValueError, match="fresh waiting"):
        replace(scenario, tasks=(touched,) + scenario.tasks[1:])


@pytest.mark.parametrize(
    "text",
    [
        '{"format_version": 1, "format_version": 1}',
        '{"config": {"speed": 1, "speed": 2}}',
        '{"value": NaN}',
        '{"value": Infinity}',
        '{"value": -Infinity}',
        "[1, 2]",
        "{invalid JSON",
    ],
)
def test_malformed_json(tmp_path, text):
    path = tmp_path / "bad.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_scenario(path)


def test_from_dict_does_not_mutate_input(document):
    before = deepcopy(document)
    Scenario.from_dict(document)
    assert document == before
