from dataclasses import replace
from pathlib import Path

import pytest

from robot_fleet.models import RobotState
from robot_fleet.models.events import EventKind
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenarios import load_scenario

DEMO = Path(__file__).resolve().parents[2] / "src/robot_fleet/gui/maintenance_demo.json"


@pytest.mark.asyncio
async def test_service_demo_releases_task_repairs_at_station_and_rejoins_fleet():
    async with SimulationEngine(load_scenario(DEMO)) as engine:
        result = await engine.run_until_complete(max_sim_time=80)
        assert result.status == RunStatus.COMPLETED and result.metrics.completed == 2
        points = {e.kind: e for e in engine.events if e.robot_id == "r1"}
        assert points[EventKind.MAINTENANCE_REQUESTED].task_id == "t1"
        assert points[EventKind.TASK_RELEASED].task_id == "t1"
        arrival = points[EventKind.MAINTENANCE_STARTED].timestamp
        end = points[EventKind.MAINTENANCE_COMPLETED].timestamp
        assert arrival == points[EventKind.CHARGING_STARTED].timestamp
        assert end - arrival == pytest.approx(5)
        assert all(
            e.timestamp >= end or e.timestamp < 4
            for e in engine.events
            if e.kind == EventKind.BID_SUBMITTED and e.robot_id == "r1"
        )
        assert [(r.task_id, r.failed_robot, r.new_robot) for r in result.metrics.recoveries] == [
            ("t1", "r1", "r3")
        ]
        assert points[EventKind.TASK_COMPLETED].task_id == "t2"
        assert engine.agents["r1"].robot.position not in engine.grid.chargers


@pytest.mark.asyncio
async def test_failed_body_on_north_dock_redirects_waiting_robot_to_south_dock():
    demo = load_scenario(DEMO.with_name("demo.json"))
    async with SimulationEngine(demo) as engine:
        while engine.agents["r1"].robot.state != RobotState.CHARGING:
            assert engine.clock.time < 10
            await engine.step()
        engine.fail_robot("r1")
        for _ in range(400):
            await engine.step()
            if engine.agents["r2"].robot.state == RobotState.CHARGING:
                break
        assert engine.agents["r1"].robot.position == (0, 0)
        assert engine.agents["r2"].robot.state == RobotState.CHARGING
        assert engine.agents["r2"].robot.position == (0, 9)


@pytest.mark.asyncio
async def test_repair_time_only_elapses_on_station_with_working_drive():
    source = load_scenario(DEMO)
    # No tasks. Run-until-complete must still reach the fault and later restoration.
    source = replace(
        source,
        tasks=(),
        scheduled_events=(
            ScheduledAction(1, ActionKind.MAINTENANCE, "r1"),
            ScheduledAction(7, ActionKind.ROBOT_FAILURE, "r1"),
            ScheduledAction(9, ActionKind.MAINTENANCE, "r1"),
            ScheduledAction(20, ActionKind.ROBOT_RESTORE, "r1"),
        ),
    )
    async with SimulationEngine(source) as engine:
        result = await engine.run_until_complete(max_sim_time=50)
        assert result.status == RunStatus.COMPLETED
        starts = [e.timestamp for e in engine.events if e.kind == EventKind.MAINTENANCE_STARTED]
        assert len(starts) == 2 and starts[0] < 7 and starts[1] >= 20
        end = next(e.timestamp for e in engine.events if e.kind == EventKind.MAINTENANCE_COMPLETED)
        assert (7 - starts[0]) + (end - starts[1]) == pytest.approx(5, abs=0.11)
        assert any(e.kind == EventKind.MAINTENANCE_UNAVAILABLE for e in engine.events)


@pytest.mark.asyncio
async def test_repeated_manual_service_request_does_not_restart_repair_and_reset_clears_it():
    source = replace(load_scenario(DEMO), tasks=(), scheduled_events=())
    async with SimulationEngine(source) as engine:
        engine.request_maintenance("r1")
        for _ in range(70):
            await engine.step()
        before = engine.snapshot().agents[0].mobility.maintenance_remaining
        assert 0 < before < 5
        engine.request_maintenance("r1")
        assert engine.snapshot().agents[0].mobility.maintenance_remaining == before
        await engine.reset()
        assert engine.snapshot().agents[0].mobility.maintenance_remaining is None
