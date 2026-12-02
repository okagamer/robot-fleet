import pytest

from robot_fleet.models import CommunicationConfig, Robot, Task
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from tests.integration.test_m4_engine import steps
from tests.m4_support import config, scene


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [3, 5, 10, 20])
async def test_parallel_routes_at_target_fleet_sizes(size):
    robots = tuple(Robot(f"r{i:02}", (0, i)) for i in range(size))
    source = scene(grid=GridMap(size + 2, size + 1), robots=robots, settings=config(robot_speed=20))
    async with SimulationEngine(source) as engine:
        for i, robot in enumerate(robots):
            await engine.agents[robot.id].mobility.plan(engine.grid, (size, i), "park")
        await steps(engine, 30)
        assert all(
            engine.agents[robot.id].robot.position == (size, i) for i, robot in enumerate(robots)
        )
        assert engine.metrics().total_distance == size * size


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(5))
async def test_ownership_faults_do_not_weaken_physical_invariants(seed):
    settings = config(
        communication=CommunicationConfig(latency=0.1, jitter=0.05, packet_loss=0.2), seed=seed
    )
    source = scene(settings=settings, tasks=(Task("job", (4, 2), service_duration=1),))
    async with SimulationEngine(source) as engine:
        for _ in range(150):
            if engine._complete():
                break
            await steps(engine, 1)
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status in {RunStatus.COMPLETED, RunStatus.TIME_LIMIT, RunStatus.BLOCKED}
        engine.assert_invariants()
        if result.status == RunStatus.COMPLETED:
            assert result.metrics.completed == 1
        else:
            assert result.metrics.completed == 0
