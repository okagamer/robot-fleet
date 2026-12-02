import asyncio

import pytest

from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from tests.integration.test_m3_engine import scenario


@pytest.mark.asyncio
async def test_running_driver_acknowledges_pause_at_tick_boundary_and_can_resume():
    async with SimulationEngine(scenario()) as engine:
        driver = asyncio.create_task(engine.run_until_complete(max_sim_time=30))
        ready = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(ready.set_result, None)
        await ready
        engine.pause()
        paused = await driver
        assert paused.status == RunStatus.PAUSED and paused.steps == 1
        assert not engine.clock.running
        before = engine.snapshot(), engine.events
        assert engine.clock.advance(100) == 0.1
        assert engine.network.pump() == 0
        assert (engine.snapshot(), engine.events) == before
        resumed = await engine.run_until_complete(max_sim_time=30)
        assert resumed.status == RunStatus.COMPLETED
        assert resumed.metrics.completed == 3
