from dataclasses import replace

import pytest

from robot_fleet.models import (
    ChargingConfig,
    ChargingStation,
    EnergyConfig,
    Robot,
    RobotState,
    Task,
)
from robot_fleet.models.events import EventKind
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from tests.integration.test_m4_engine import steps
from tests.m4_support import config, scene


@pytest.mark.asyncio
async def test_two_slot_capacity_charges_concurrently_without_colocation():
    grid = GridMap(5, 4, chargers=frozenset({(0, 0), (1, 0)}))
    station = ChargingStation("dock", (0, 0), 2, 20, ((0, 0), (1, 0)))
    source = scene(
        grid=grid,
        settings=config(charging=True),
        stations=(station,),
        robots=(Robot("a", (0, 1), battery=20), Robot("b", (1, 1), battery=22)),
    )
    async with SimulationEngine(source) as engine:
        concurrent = False
        for _ in range(100):
            await steps(engine, 1)
            concurrent |= (
                sum(a.robot.state == RobotState.CHARGING for a in engine.agents.values()) == 2
            )
            assert len(engine.chargers.reservations) <= 2
        assert concurrent and engine.metrics().charging_sessions == 2
        assert not engine.chargers.reservations
        assert all(r.robot.position not in grid.chargers for r in engine.agents.values())
        assert engine.metrics().total_energy_consumed > 0


@pytest.mark.asyncio
async def test_charging_clamps_at_max_and_consumption_is_not_net_battery_delta():
    grid = GridMap(4, 3, chargers=frozenset({(0, 0)}))
    cfg = replace(config(charging=True), charging=ChargingConfig(resume_work_threshold=100))
    source = scene(
        grid=grid,
        settings=cfg,
        robots=(Robot("a", (0, 0), battery=20),),
        stations=(ChargingStation("dock", (0, 0), charging_rate=1000),),
    )
    async with SimulationEngine(source) as engine:
        peak = 0
        for _ in range(40):
            await steps(engine, 1)
            peak = max(peak, engine.agents["a"].robot.battery)
            assert 0 < engine.agents["a"].robot.battery <= 100
        assert peak == 100 and engine.agents["a"].robot.battery > 20
        assert engine.metrics().total_energy_consumed > 0
        assert engine.metrics().charging_sessions == 1
        assert engine.agents["a"].robot.position != (0, 0)
        assert any(e.kind == EventKind.CHARGER_RELEASED for e in engine.events)


@pytest.mark.asyncio
async def test_low_battery_refuses_bid_until_charge_and_then_resumes_work():
    source = scene(
        grid=GridMap(6, 4, chargers=frozenset({(0, 0)})),
        settings=config(charging=True),
        robots=(Robot("a", (0, 1), battery=20),),
        tasks=(Task("job", (4, 2), service_duration=0.2),),
    )
    async with SimulationEngine(source) as engine:
        await steps(engine, 5)
        assert not any(e.kind == EventKind.BID_SUBMITTED for e in engine.events)
        result = await engine.run_until_complete(max_sim_time=40)
        assert result.status == RunStatus.COMPLETED and result.metrics.charging_sessions == 1
        complete = next(e for e in engine.events if e.kind == EventKind.CHARGING_COMPLETED)
        bid = next(e for e in engine.events if e.kind == EventKind.BID_SUBMITTED)
        assert bid.timestamp > complete.timestamp


@pytest.mark.asyncio
@pytest.mark.parametrize("battery", [0.5, 10, 15])
async def test_critical_battery_without_reachable_charger_reports_energy_failure(battery):
    source = scene(robots=(Robot("a", (0, 0), battery=battery),), settings=config(charging=True))
    async with SimulationEngine(source) as engine:
        await steps(engine, 2)
        assert engine.agents["a"].robot.state == RobotState.FAILED
        assert engine.agents["a"].robot.position == (0, 0)
        assert any(e.kind == EventKind.ENERGY_FAILURE for e in engine.events)
        assert engine.occupancy.occupant((0, 0)) == "a"


@pytest.mark.asyncio
async def test_unreachable_return_charger_declines_even_full_battery_task():
    grid = GridMap(7, 2, frozenset({(2, 0), (2, 1)}), frozenset({(0, 0)}))
    source = scene(
        grid=grid,
        settings=config(charging=True),
        robots=(Robot("a", (4, 0)),),
        tasks=(Task("job", (6, 1), service_duration=0.2),),
    )
    async with SimulationEngine(source) as engine:
        await steps(engine, 30)
        assert not any(e.kind == EventKind.BID_SUBMITTED for e in engine.events)
        assert engine.metrics().completed == 0 and engine.agents["a"].robot.position == (4, 0)


@pytest.mark.asyncio
async def test_failed_charging_robot_releases_claim_but_body_still_blocks_capacity():
    grid = GridMap(5, 3, chargers=frozenset({(0, 0)}))
    source = scene(
        grid=grid,
        settings=config(charging=True),
        robots=(Robot("a", (0, 0), battery=20), Robot("b", (1, 0), battery=22)),
    )
    async with SimulationEngine(source) as engine:
        await steps(engine, 10)
        assert engine.agents["a"].robot.state == RobotState.CHARGING
        engine.fail_robot("a")
        await steps(engine, 10)
        assert "a" not in engine.chargers.reservations and "b" not in engine.chargers.reservations
        assert engine.occupancy.occupant((0, 0)) == "a"
        engine.schedule(ScheduledAction(engine.clock.time, ActionKind.REMOVE_ROBOT, "a"))
        await steps(engine, 100)
        assert any(
            e.kind == EventKind.CHARGING_STARTED and e.robot_id == "b" for e in engine.events
        )


@pytest.mark.asyncio
async def test_energy_unsafe_lease_is_released_and_robot_immediately_seeks_charge():
    free = {(x, 1) for x in range(7)} | {(0, 0)}
    grid = GridMap(
        7,
        3,
        frozenset((x, y) for x in range(7) for y in range(3) if (x, y) not in free),
        frozenset({(0, 1)}),
    )
    settings = config(
        charging=True,
        energy=EnergyConfig(
            movement_per_cell=1, working_per_second=1, idle_per_second=5, charging_per_second=100
        ),
    )
    source = scene(
        grid=grid,
        settings=settings,
        robots=(Robot("a", (1, 1), battery=95), Robot("b", (3, 1)), Robot("c", (0, 0))),
        tasks=(Task("job", (5, 1), service_duration=5),),
        actions=(ScheduledAction(0, ActionKind.ROBOT_FAILURE, "b"),),
    )
    async with SimulationEngine(source) as engine:
        for _ in range(120):
            await steps(engine, 1)
            if engine.metrics().charging_sessions:
                break
        assert engine.metrics().low_battery_releases >= 1
        assert engine.metrics().charging_sessions >= 1
        assert engine.agents["a"].robot.current_task is None
        assert not engine.agents["a"].ownership.owns("job")
        assert engine.agents["a"]._service_elapsed == 0


@pytest.mark.asyncio
async def test_blocked_charger_route_reselection_remains_valid():
    grid = GridMap(6, 3, chargers=frozenset({(0, 0), (5, 0)}))
    source = scene(
        grid=grid,
        settings=config(charging=True),
        robots=(Robot("a", (1, 0), battery=20),),
        actions=(
            ScheduledAction(0.2, ActionKind.OBSTACLE_ADD, position=(0, 1)),
            ScheduledAction(0.2, ActionKind.OBSTACLE_ADD, position=(1, 0)),
        ),
    )
    # Insertion under a robot is explicitly invalid, never a hidden displacement.
    async with SimulationEngine(source) as engine:
        with pytest.raises(ValueError):
            await steps(engine, 3)
        assert engine.agents["a"].robot.position == (1, 0)
