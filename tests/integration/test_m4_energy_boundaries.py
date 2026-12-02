from dataclasses import replace

import pytest

from robot_fleet.models import ChargingStation, Robot, RobotState, Task
from robot_fleet.models.events import EventKind
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from tests.integration.test_m4_engine import steps
from tests.m4_support import config, scene


@pytest.mark.asyncio
async def test_valid_map_fault_blocks_selected_charger_and_agent_selects_alternative():
    # Isolate the left dock after reservation, before the first movement.
    grid = GridMap(6, 3, chargers=frozenset({(0, 0), (5, 0)}))
    source = scene(
        grid=grid,
        settings=config(charging=True),
        robots=(Robot("a", (1, 1), battery=20),),
        actions=(
            ScheduledAction(0.2, ActionKind.OBSTACLE_ADD, position=(0, 1)),
            ScheduledAction(0.2, ActionKind.OBSTACLE_ADD, position=(1, 0)),
        ),
    )
    async with SimulationEngine(source) as engine:
        result = await engine.run_until_complete(max_sim_time=40)
        assert result.status == RunStatus.COMPLETED and result.metrics.charging_sessions == 1
        selected = [
            dict(e.details).get("station_id")
            for e in engine.events
            if e.kind == EventKind.CHARGER_SELECTED
        ]
        assert selected[0] == "grid-0-0" and "grid-5-0" in selected
        assert engine.agents["a"].robot.position not in grid.chargers
        assert any(e.kind == EventKind.ROUTE_INVALIDATED for e in engine.events)


@pytest.mark.asyncio
async def test_partial_work_is_reset_on_explicit_energy_fault_and_safe_release():
    grid = GridMap(8, 3, chargers=frozenset({(0, 0)}))
    source = scene(
        grid=grid,
        settings=config(charging=True),
        robots=(Robot("a", (1, 0)),),
        tasks=(Task("job", (3, 1), service_duration=5),),
    )
    async with SimulationEngine(source) as engine:
        for _ in range(50):
            await steps(engine, 1)
            if engine.agents["a"]._service_elapsed > 0:
                break
        actor = engine.agents["a"]
        assert actor._service_elapsed > 0
        # A unit-level battery-damage probe, not a public scenario command/teleport.
        actor.robot = replace(actor.robot, battery=16)
        actor.ownership.robot = actor.robot
        await steps(engine, 1)
        assert actor.robot.current_task is None and actor._service_elapsed == 0
        assert not actor.ownership.owns("job")
        assert engine.metrics().low_battery_releases == 1
        assert engine.metrics().completed == 0
        assert actor.mobility.mode == "charge"


@pytest.mark.asyncio
async def test_unusable_charger_exit_is_reported_not_silent_permanent_camping():
    source = scene(
        grid=GridMap(1, 1, chargers=frozenset({(0, 0)})),
        settings=config(charging=True),
        robots=(Robot("a", (0, 0), battery=20),),
        stations=(ChargingStation("dock", (0, 0), charging_rate=100),),
    )
    async with SimulationEngine(source) as engine:
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.BLOCKED
        assert result.metrics.charging_sessions == 1
        assert engine.occupancy.robot_position("a") == (0, 0)
        assert engine.snapshot().agents[0].mobility.waiting_reason == "charger exit blocked"


@pytest.mark.asyncio
async def test_closing_active_session_releases_logical_claims_and_waiters():
    source = scene(
        grid=GridMap(4, 3, chargers=frozenset({(0, 0)})),
        settings=config(charging=True),
        robots=(Robot("a", (0, 0), battery=20), Robot("b", (1, 0), battery=22)),
    )
    engine = SimulationEngine(source)
    await steps(engine, 5)
    assert engine.chargers.requests and engine.chargers.reservations
    await engine.close()
    assert not engine.chargers.requests and not engine.chargers.reservations
    assert engine.occupancy.occupant((0, 0)) == "a"


@pytest.mark.asyncio
@pytest.mark.parametrize("claimed", [False, True])
async def test_charging_invariant_requires_matching_physical_slot(claimed):
    source = scene(
        grid=GridMap(4, 3, chargers=frozenset({(0, 0)})),
        settings=config(charging=True),
        robots=(Robot("a", (1, 0)),),
    )
    async with SimulationEngine(source) as engine:
        if claimed:
            station = engine.chargers.views()[0].station.station_id
            engine.chargers.request("a", station, (0, 0))
            engine.chargers.allocate(engine.occupancy.positions)
        engine.agents["a"].robot = replace(engine.agents["a"].robot, state=RobotState.CHARGING)
        with pytest.raises(RuntimeError, match="charging without a physical slot claim"):
            engine.assert_invariants()


@pytest.mark.asyncio
async def test_failure_motion_invariant_detects_corrupted_pose_without_accepting_it():
    async with SimulationEngine(scene(robots=(Robot("a", (0, 0)),))) as engine:
        engine.fail_robot("a")
        engine.agents["a"].robot = replace(engine.agents["a"].robot, position=(1, 0))
        with pytest.raises(RuntimeError, match="failed robot moved"):
            engine.assert_invariants()
