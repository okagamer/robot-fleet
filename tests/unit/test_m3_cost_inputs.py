from dataclasses import replace
from itertools import permutations

import pytest

from robot_fleet.models import (
    BidWeights,
    CommunicationStatus,
    Robot,
    RobotState,
    SimulationConfig,
    Task,
)
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenarios import Scenario, load_scenario, save_scenario
from robot_fleet.task_allocation.cost import choose_winner, effective_priority, estimate_bid


@pytest.mark.parametrize("distance", [0, 1, 2, 5, 10])
@pytest.mark.parametrize("workload", [0, 1, 3])
def test_cost_formula_and_feasible_route(distance, workload):
    config = SimulationConfig()
    robot = Robot("r", (0, 0), battery=90)
    task = Task("t", (distance, 0), service_duration=2)
    estimate = estimate_bid(GridMap(12, 2), robot, task, config, workload=workload)
    assert estimate is not None
    energy = distance * 0.5 + 0.2 + (distance + 2 + 6) * 0.01
    assert estimate.energy == pytest.approx(energy)
    assert estimate.cost == pytest.approx(distance + 10 + energy + workload)
    assert estimate.distance == len(estimate.route) == distance
    assert estimate.route == tuple((x, 0) for x in range(1, distance + 1))


@pytest.mark.parametrize(
    "weights", [BidWeights(1, 0, 0), BidWeights(0, 1, 0), BidWeights(0, 0, 1), BidWeights(3, 2, 5)]
)
def test_weights_independently_change_components(weights):
    config = SimulationConfig(auction=replace(SimulationConfig().auction, weights=weights))
    estimate = estimate_bid(
        GridMap(6, 3), Robot("r", (0, 0), battery=70), Task("t", (4, 0)), config, workload=2
    )
    assert estimate.cost == pytest.approx(
        4 * weights.distance + (30 + estimate.energy) * weights.energy + 2 * weights.workload
    )


@pytest.mark.parametrize("state", [RobotState.FAILED, RobotState.OFFLINE, RobotState.CHARGING])
def test_unavailable_robot_cannot_bid(state):
    assert (
        estimate_bid(
            GridMap(4, 4), Robot("r", (0, 0), state=state), Task("t", (1, 1)), SimulationConfig()
        )
        is None
    )


@pytest.mark.parametrize("battery", [0, 1, 15, 25, 26])
def test_battery_feasibility_declines_low_or_insufficient_energy(battery):
    robot = Robot(
        "r", (0, 0), battery=battery, state=RobotState.FAILED if battery == 0 else RobotState.IDLE
    )
    assert estimate_bid(GridMap(100, 2), robot, Task("t", (80, 0)), SimulationConfig()) is None


def test_battery_penalty_and_disconnection():
    grid, task, config = GridMap(4, 4), Task("t", (2, 0)), SimulationConfig()
    full = estimate_bid(grid, Robot("r", (0, 0)), task, config)
    depleted = estimate_bid(grid, Robot("r", (0, 0), battery=60), task, config)
    assert depleted.cost - full.cost == pytest.approx(40)
    assert (
        estimate_bid(
            grid,
            Robot("r", (0, 0), communication_status=CommunicationStatus.DISCONNECTED),
            task,
            config,
        )
        is None
    )


def test_actual_path_not_manhattan_and_unreachable():
    grid = GridMap(5, 5, frozenset({(1, y) for y in range(4)}))
    estimate = estimate_bid(grid, Robot("r", (0, 0)), Task("t", (2, 0)), SimulationConfig())
    assert estimate.distance == 10
    assert all(grid.is_walkable(cell) for cell in estimate.route)
    blocked = grid.add_obstacle((1, 4))
    assert estimate_bid(blocked, Robot("r", (0, 0)), Task("t", (2, 0)), SimulationConfig()) is None
    assert estimate_bid(grid, Robot("r", (0, 0)), Task("t", (1, 0)), SimulationConfig()) is None


@pytest.mark.parametrize("entries", list(permutations([("r3", 5), ("r1", 2), ("r2", 2)])))
def test_deterministic_ties_independent_of_bid_order(entries):
    assert choose_winner(dict(entries)) == "r1"
    assert choose_winner({}) is None


@pytest.mark.parametrize("cost", [-1, True, float("nan"), float("inf")])
def test_invalid_cost_rejected(cost):
    with pytest.raises(ValueError):
        choose_winner({"r": cost})


@pytest.mark.parametrize("now, expected", [(0, 1), (29.9, 1), (30, 2), (60, 3)])
def test_priority_aging(now, expected):
    assert effective_priority(Task("old", (0, 0)), now, 30) == expected
    assert effective_priority(Task("new", (0, 0), priority=4, created_at=now), now, 30) == 4


@pytest.mark.parametrize(
    "fields",
    [
        {"at": -1},
        {"at": True},
        {"at": float("nan")},
        {"kind": "DISCONNECT"},
        {"robot_id": None},
        {"robot_id": ""},
        {"peer_id": "r2"},
        {"task": Task("t", (1, 1))},
        {"position": (1, 1)},
    ],
)
def test_invalid_scheduled_robot_action(fields):
    with pytest.raises(ValueError):
        ScheduledAction(**({"at": 1, "kind": ActionKind.ROBOT_FAILURE, "robot_id": "r1"} | fields))


@pytest.mark.parametrize("kind", [ActionKind.LINK_BLOCK, ActionKind.LINK_RESTORE])
@pytest.mark.parametrize("peer", [None, "", "r1"])
def test_invalid_links(kind, peer):
    with pytest.raises(ValueError):
        ScheduledAction(1, kind, "r1", peer)


@pytest.mark.parametrize("kind", [ActionKind.OBSTACLE_ADD, ActionKind.OBSTACLE_REMOVE])
@pytest.mark.parametrize("position", [None, [1, 1], (-1, 0), (True, 0)])
def test_invalid_obstacle_action(kind, position):
    with pytest.raises(ValueError):
        ScheduledAction(1, kind, position=position)


def test_arrivals_need_fresh_tasks_and_valid_time():
    with pytest.raises(ValueError):
        ScheduledAction(1, ActionKind.TASK_ARRIVAL, task=Task("t", (1, 1), created_at=2))
    with pytest.raises(ValueError):
        ScheduledAction(1, ActionKind.TASK_ARRIVAL, task=Task("t", (1, 1)).assign("r", 0))
    with pytest.raises(ValueError):
        ScheduledAction(1, ActionKind.TASK_ARRIVAL)


def test_scheduled_scenario_strict_round_trip(tmp_path):
    source = load_scenario("examples/scenarios/m3_failure_demo.json")
    path = tmp_path / "scenario.json"
    save_scenario(source, path)
    assert load_scenario(path) == source
    assert Scenario.from_dict(source.to_dict()) == source
    data = source.to_dict()
    data["scheduled_events"][0]["typo"] = True
    with pytest.raises(ValueError):
        Scenario.from_dict(data)


@pytest.mark.parametrize(
    "action",
    [
        ScheduledAction(1, ActionKind.ROBOT_FAILURE, "unknown"),
        ScheduledAction(1, ActionKind.LINK_BLOCK, "r1", "unknown"),
        ScheduledAction(1, ActionKind.TASK_ARRIVAL, task=Task("t", (2, 0))),
        ScheduledAction(1, ActionKind.OBSTACLE_ADD, position=(4, 4)),
    ],
)
def test_scheduled_scenario_rejects_unknown_ids_duplicates_and_bounds(action):
    with pytest.raises(ValueError):
        Scenario(
            "invalid",
            GridMap(4, 4),
            SimulationConfig(),
            (Robot("r1", (0, 0)),),
            (Task("t", (1, 0)),),
            (action,),
        )
