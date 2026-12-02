import asyncio
import json
import subprocess
import sys
from dataclasses import FrozenInstanceError

import pytest

from robot_fleet.models import Robot, Task
from robot_fleet.models.events import EventKind
from robot_fleet.models.motion import ChargingStation
from robot_fleet.navigation.grid import GridMap
from robot_fleet.navigation.reservations import RejectionReason
from robot_fleet.simulation.engine import SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenarios import Scenario, load_scenario
from tests.integration.test_m4_engine import steps
from tests.m4_support import config, scene


@pytest.mark.asyncio
async def test_actor_execution_creates_no_position_change_and_old_route_receipt_is_rejected():
    async with SimulationEngine(
        scene(robots=(Robot("a", (0, 0)),), settings=config(robot_speed=20))
    ) as engine:
        agent = engine.agents["a"]
        engine.clock.start()
        await agent.mobility.plan(engine.grid, (4, 0), "park")
        engine.clock.advance()
        await agent._execute(engine.grid)
        assert agent.robot.position == (0, 0)
        intent = agent.mobility.intent(0)
        await agent.mobility.plan(engine.grid, (4, 1), "park")
        result = engine.reservations.resolve(
            engine.occupancy,
            engine.grid,
            (intent,),
            versions={"a": agent.mobility.version},
            tick=engine.clock.ticks,
            timestamp=engine.clock.time,
        )
        assert not result.accepted and result.rejected[0].reason == RejectionReason.STALE
        assert engine.occupancy.robot_position("a") == (0, 0)


@pytest.mark.asyncio
async def test_four_way_cycle_can_yield_without_edge_or_vertex_collision():
    robots = (Robot("a", (0, 0)), Robot("b", (1, 0)), Robot("c", (1, 1)), Robot("d", (0, 1)))
    async with SimulationEngine(scene(grid=GridMap(3, 3), robots=robots)) as engine:
        for robot, target in zip("abcd", ((1, 0), (1, 1), (0, 1), (0, 0)), strict=True):
            await engine.agents[robot].mobility.plan(engine.grid, target, "park")
        await steps(engine, 70)
        assert engine.metrics().deadlocks_detected > 0 and engine.metrics().deadlocks_resolved > 0
        assert any(e.kind == EventKind.ROBOT_YIELDED for e in engine.events)


@pytest.mark.asyncio
async def test_restore_clears_obsolete_navigation_mode_and_keeps_physical_pose():
    source = scene(robots=(Robot("a", (0, 0)),), tasks=(Task("job", (4, 1), service_duration=1),))
    async with SimulationEngine(source) as engine:
        await steps(engine, 12)
        assert engine.agents["a"].robot.current_task == "job"
        engine.fail_robot("a")
        position = engine.agents["a"].robot.position
        engine.restore_robot("a")
        assert engine.agents["a"].mobility.mode is None
        await steps(engine, 2)
        assert engine.agents["a"].robot.position == position
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.metrics.completed == 1


@pytest.mark.asyncio
async def test_removed_audit_record_is_not_a_physical_body_under_a_new_obstacle():
    actions = (
        ScheduledAction(0, ActionKind.ROBOT_FAILURE, "a"),
        ScheduledAction(0, ActionKind.REMOVE_ROBOT, "a"),
        ScheduledAction(0, ActionKind.OBSTACLE_ADD, position=(0, 0)),
    )
    async with SimulationEngine(scene(robots=(Robot("a", (0, 0)),), actions=actions)) as engine:
        await steps(engine, 1)
        snapshot = engine.snapshot()
        assert snapshot.occupancy == () and snapshot.agents[0].mobility.removed
        assert snapshot.robots[0].position == (0, 0)
        assert (0, 0) in snapshot.grid.obstacles


@pytest.mark.asyncio
async def test_snapshot_is_detached_gui_independent_and_controls_cancel_cleanly():
    source = load_scenario("examples/scenarios/m4_charging_demo.json")
    async with SimulationEngine(source) as engine:
        await steps(engine, 20)
        snapshot = engine.snapshot()
        with pytest.raises(FrozenInstanceError):
            snapshot.agents[0].mobility.path_version = 99
        data = snapshot.to_dict()
        data["robots"][0]["battery"] = 1
        assert engine.snapshot().robots[0].battery != 1
        assert snapshot.stations and snapshot.occupancy
        driver = asyncio.create_task(engine.run_until_complete(max_sim_time=100))
        ready = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(ready.set_result, None)
        await ready
        driver.cancel()
        with pytest.raises(asyncio.CancelledError):
            await driver
        await engine.close()
        assert not any(task.get_name().startswith("robot:") for task in asyncio.all_tasks())


@pytest.mark.parametrize("name", ["collision", "deadlock", "charging"])
def test_scenario_schema_roundtrip(name):
    source = load_scenario(f"examples/scenarios/m4_{name}_demo.json")
    assert Scenario.from_dict(source.to_dict()) == source


@pytest.mark.parametrize("value", [[], None, 42, True])
def test_malformed_event_kind_is_value_error(value):
    data = scene().to_dict()
    data["scheduled_events"] = [{"at": 0, "kind": value}]
    with pytest.raises(ValueError):
        Scenario.from_dict(data)


@pytest.mark.parametrize("field", ["motion", "charging"])
def test_unknown_policy_fields_are_rejected(field):
    data = scene().to_dict()
    data["config"][field]["unknown"] = 1
    with pytest.raises(ValueError):
        Scenario.from_dict(data)


def test_charger_capacity_requires_explicit_nonoverlapping_grid_slots():
    with pytest.raises(ValueError):
        scene(stations=(ChargingStation("dock", (0, 0)),))
    grid = GridMap(3, 3, chargers=frozenset({(0, 0)}))
    with pytest.raises(ValueError):
        scene(
            grid=grid,
            robots=(Robot("a", (1, 0)),),
            stations=(ChargingStation("a", (0, 0)), ChargingStation("b", (0, 0))),
        )


@pytest.mark.parametrize("name", ["collision", "deadlock", "charging"])
def test_m4_cli_reports_real_metrics_and_profile(name):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "robot_fleet",
            "simulate",
            f"examples/scenarios/m4_{name}_demo.json",
            "--until-complete",
            "--max-time",
            "60",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["execution_profile"] == "M4_RESERVATIONS"
    assert data["status"] == "COMPLETED"
    assert "deadlocks_detected" in data["metrics"] and "charging_sessions" in data["metrics"]


def test_explicit_m4_flag_on_legacy_file_does_not_claim_legacy_safety():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "robot_fleet",
            "simulate",
            "examples/scenarios/demo.json",
            "--collision-safe",
            "--steps",
            "2",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (
        result.returncode == 0
        and json.loads(result.stdout)["execution_profile"] == "M4_RESERVATIONS"
    )
