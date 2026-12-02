from dataclasses import replace

import pytest

from robot_fleet.models import EnergyConfig, Robot, RobotState, Task
from robot_fleet.models.events import EventKind
from robot_fleet.simulation.engine import SimulationEngine
from tests.integration.test_m3_engine import configuration, events, scenario


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["movement", "service"])
async def test_zero_reserve_exact_depletion_is_a_valid_atomic_failure(stage):
    energy = EnergyConfig(
        movement_per_cell=30 if stage == "movement" else 0,
        working_per_second=30 if stage == "service" else 0,
        idle_per_second=0,
        reserve_percent=0,
    )
    config = replace(configuration(), energy=energy)
    source = scenario(
        config=config,
        robots=(Robot("r1", (0, 0), battery=30),),
        tasks=(Task("a", (1, 0), service_duration=1),),
    )
    async with SimulationEngine(source) as engine:
        result = await engine.run_until_complete(max_steps=100, max_sim_time=10)
        robot = engine.snapshot().robots[0]
        assert robot.position == (1, 0) and robot.travelled_distance == 1
        assert robot.state == RobotState.FAILED and robot.battery == 0
        assert robot.current_task is None and not robot.route and robot.velocity == (0, 0)
        assert result.metrics.completed == 0 and result.metrics.failed_robots == 1
        assert result.metrics.total_energy_consumed == 30
        assert len(events(engine, EventKind.ROBOT_MOVED)) == 1
        assert len(events(engine, EventKind.ROBOT_FAILED)) == 1
        engine.assert_invariants()
