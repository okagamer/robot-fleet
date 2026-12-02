import json
from dataclasses import replace

import pytest

from robot_fleet.models import Robot, RobotState
from robot_fleet.models.events import EventKind
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenarios import load_scenario
from tests.m4_support import config, corridor, scene


async def steps(engine, count):
    for _ in range(count):
        snapshot = await engine.step()
        positions = [pos for _, pos in snapshot.occupancy]
        assert len(set(positions)) == len(positions)
        assert all(snapshot.grid.is_walkable(pos) for pos in positions)
        engine.assert_invariants()


@pytest.mark.asyncio
async def test_real_deadlock_episode_recovers_without_reallocating_owned_tasks():
    source = load_scenario("examples/scenarios/m4_deadlock_demo.json")
    async with SimulationEngine(source) as engine:
        while engine.clock.time < 15 and not engine._complete():
            await steps(engine, 1)
        assert all(task.status.value == "COMPLETED" for task in engine.snapshot().tasks)
        summary = engine.metrics()
        assert summary.deadlocks_detected >= 1 and summary.deadlocks_resolved >= 1
        assert summary.edge_swaps_prevented > 0 and summary.reassignments == 0
        yielded = [e.robot_id for e in engine.events if e.kind == EventKind.ROBOT_YIELDED]
        assert yielded
        assert yielded[0] in {"r1", "r2"}
        assert summary.total_movement_wait_time > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["collision", "deadlock", "charging"])
async def test_m4_presets_complete_and_every_published_state_is_safe(name):
    source = load_scenario(f"examples/scenarios/m4_{name}_demo.json")
    async with SimulationEngine(source) as engine:
        for _ in range(1200):
            if engine._complete():
                break
            await steps(engine, 1)
        assert engine._complete(), engine.snapshot()
        snapshot = engine.snapshot()
        assert snapshot.collision_safe
        json.dumps(snapshot.to_dict(), allow_nan=False)
        json.dumps(engine.metrics().to_dict(), allow_nan=False)
        if name == "collision":
            assert engine.metrics().movement_conflicts > 0
        if name == "charging":
            assert (
                engine.metrics().charging_sessions >= 2 and engine.metrics().charger_wait_time > 0
            )


@pytest.mark.asyncio
async def test_same_target_loser_waits_and_then_progresses():
    robots = (Robot("a", (0, 1)), Robot("b", (2, 1)))
    async with SimulationEngine(scene(robots=robots)) as engine:
        for robot in engine.agents.values():
            await robot.mobility.plan(engine.grid, (1, 1), "park")
        await steps(engine, 5)
        assert engine.agents["a"].robot.position == (1, 1)
        assert engine.agents["b"].robot.position == (2, 1)
        assert engine.agents["b"].robot.state == RobotState.WAITING
        assert engine.agents["b"].mobility.blocker == "a"
        await engine.agents["a"].mobility.plan(engine.grid, (1, 0), "park")
        await steps(engine, 10)
        assert engine.agents["b"].robot.position == (1, 1)
        assert any(
            e.kind == EventKind.ROBOT_WAIT_ENDED and e.robot_id == "b" for e in engine.events
        )


@pytest.mark.asyncio
async def test_three_robot_waiting_chain_and_idle_blocker_yields():
    free = {(x, 1) for x in range(6)} | {(3, 0)}
    grid = GridMap(
        6, 2, frozenset((x, y) for x in range(6) for y in range(2) if (x, y) not in free)
    )
    robots = tuple(Robot(r, (i, 1)) for i, r in enumerate("abcd"))
    async with SimulationEngine(scene(robots=robots, grid=grid)) as engine:
        for i, r in enumerate("abc"):
            await engine.agents[r].mobility.plan(grid, (i + 1, 1), "park")
        await steps(engine, 40)
        assert engine.agents["d"].robot.position == (3, 0)
        assert all(engine.agents[r].robot.position == (i + 1, 1) for i, r in enumerate("abc"))
        assert any(e.kind == EventKind.DEADLOCK_DETECTED for e in engine.events)


@pytest.mark.asyncio
async def test_failed_body_blocks_corridor_and_physical_removal_frees_it():
    robots = (Robot("a", (1, 2)), Robot("b", (3, 2)), Robot("c", (2, 1)))
    async with SimulationEngine(scene(robots=robots, grid=corridor())) as engine:
        engine.fail_robot("b")
        await engine.agents["a"].mobility.plan(engine.grid, (7, 2), "park")
        await steps(engine, 20)
        assert engine.agents["a"].robot.position == (2, 2)
        assert engine.occupancy.occupant((3, 2)) == "b"
        stopped = engine.agents["b"].robot
        engine.schedule(ScheduledAction(engine.clock.time, ActionKind.REMOVE_ROBOT, "b"))
        await steps(engine, 50)
        assert engine.agents["a"].robot.position == (7, 2)
        assert engine.agents["b"].robot == stopped
        assert engine.agents["b"].mobility.removed
        assert engine.occupancy.robot_position("b") is None
        with pytest.raises(ValueError):
            engine.restore_robot("b")


@pytest.mark.asyncio
async def test_unsolvable_full_corridor_stops_with_diagnostic_not_collision():
    source = scene(grid=GridMap(2, 1), robots=(Robot("a", (0, 0)), Robot("b", (1, 0))))
    async with SimulationEngine(source) as engine:
        await engine.agents["a"].mobility.plan(engine.grid, (1, 0), "park")
        await engine.agents["b"].mobility.plan(engine.grid, (0, 0), "park")
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.BLOCKED and result.metrics.deadlocks_detected > 0
        assert engine.occupancy.robot_position("a") == (0, 0)
        assert engine.occupancy.robot_position("b") == (1, 0)
        assert any(e.kind == EventKind.MOTION_BLOCKED for e in engine.events)


@pytest.mark.asyncio
async def test_dynamic_obstacle_invalidates_route_without_static_map_pollution():
    async with SimulationEngine(scene(robots=(Robot("a", (0, 1)),))) as engine:
        await engine.agents["a"].mobility.plan(engine.grid, (5, 1), "park")
        before = engine.agents["a"].mobility.version
        engine.schedule(ScheduledAction(0.1, ActionKind.OBSTACLE_ADD, position=(1, 1)))
        await steps(engine, 45)
        assert engine.agents["a"].robot.position == (5, 1)
        assert engine.agents["a"].mobility.version > before
        assert engine.grid.obstacles == frozenset({(1, 1)})
        assert any(e.kind == EventKind.ROUTE_INVALIDATED for e in engine.events)
        engine.schedule(
            ScheduledAction(engine.clock.time, ActionKind.OBSTACLE_REMOVE, position=(1, 1))
        )
        await steps(engine, 1)
        assert not engine.grid.obstacles


@pytest.mark.asyncio
async def test_collision_replanning_uses_temporary_occupancy():
    robots = (Robot("a", (0, 1)), Robot("b", (2, 1)))
    async with SimulationEngine(scene(robots=robots)) as engine:
        await engine.agents["a"].mobility.plan(engine.grid, (4, 1), "park")
        await steps(engine, 45)
        assert engine.agents["a"].robot.position == (4, 1)
        assert engine.metrics().conflict_replans > 0 and not engine.grid.obstacles


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(5))
async def test_seeded_reproducibility_pause_reset_and_charger_cleanup(seed):
    source = load_scenario("examples/scenarios/m4_charging_demo.json")
    source = replace(source, config=replace(source.config, seed=seed))
    async with SimulationEngine(source) as engine:
        await steps(engine, 15)
        engine.pause()
        before = engine.snapshot()
        assert engine.clock.advance(100) == before.time and engine.network.pump() == 0
        assert engine.snapshot() == before
        result = await engine.run_until_complete(max_sim_time=50)
        assert result.status == RunStatus.COMPLETED
        await engine.reset()
        assert not engine.chargers.requests and not engine.chargers.reservations
        second = await engine.run_until_complete(max_sim_time=50)
        assert second.metrics == result.metrics


@pytest.mark.asyncio
@pytest.mark.parametrize("speed", [1, 4, 20])
async def test_high_speed_substeps_preserve_cell_and_edge_invariants(speed):
    robots = (Robot("a", (0, 0)), Robot("b", (8, 4)))
    async with SimulationEngine(scene(robots=robots, settings=config(robot_speed=speed))) as engine:
        await engine.agents["a"].mobility.plan(engine.grid, (8, 0), "park")
        await engine.agents["b"].mobility.plan(engine.grid, (0, 4), "park")
        await steps(engine, 100)
        assert engine.agents["a"].robot.position == (8, 0) and engine.agents[
            "b"
        ].robot.position == (0, 4)
