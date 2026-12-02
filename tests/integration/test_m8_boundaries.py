import pytest

from robot_fleet.models import Robot, RobotState, Task, TaskState
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from tests.m4_support import scene


@pytest.mark.asyncio
async def test_whole_fleet_offline_preserves_work_until_a_quorum_reconnects():
    source = scene(
        robots=(Robot("a", (0, 0)), Robot("b", (8, 4)), Robot("c", (0, 4))),
        tasks=(Task("t", (2, 0), service_duration=0.2),),
    )
    async with SimulationEngine(source) as engine:
        for robot in source.robots:
            engine.disconnect_robot(robot.id)
        result = await engine.run_until_complete(max_sim_time=2)
        assert result.status == RunStatus.TIME_LIMIT
        assert result.metrics.offline_robots == 3 and result.metrics.total_distance == 0
        assert result.metrics.tasks[0].censored and result.metrics.tasks[0].attempts == 0
        engine.reconnect_robot("a")
        minority = await engine.run_until_complete(max_sim_time=4)
        assert minority.metrics.completed == 0 and minority.metrics.tasks[0].attempts == 0
        engine.reconnect_robot("b")
        final = await engine.run_until_complete(max_sim_time=30)
        assert final.status == RunStatus.COMPLETED
        assert final.metrics.tasks[0].attempts == 1
        assert engine.agents["c"].robot.state == RobotState.OFFLINE
        engine.assert_invariants()


@pytest.mark.asyncio
async def test_sealed_task_is_censored_then_completes_after_a_passage_opens():
    grid = GridMap(5, 3, frozenset((2, y) for y in range(3)))
    source = scene(
        grid=grid, robots=(Robot("a", (0, 1)),), tasks=(Task("t", (4, 1), service_duration=0.2),)
    )
    async with SimulationEngine(source) as engine:
        before = await engine.run_until_complete(max_sim_time=4)
        assert before.status == RunStatus.TIME_LIMIT
        (task,) = before.metrics.tasks
        assert task.status == TaskState.WAITING and task.censored
        assert before.metrics.total_distance == before.metrics.failed_tasks == 0
        engine.edit_obstacle((2, 1), add=False)
        after = await engine.run_until_complete(max_sim_time=30)
        assert after.status == RunStatus.COMPLETED and after.metrics.tasks[0].attempts == 1


@pytest.mark.asyncio
async def test_radio_reconnect_cannot_revive_a_failed_robot():
    async with SimulationEngine(scene()) as engine:
        engine.fail_robot("a")
        failed = engine.agents["a"].robot
        with pytest.raises(ValueError, match="failed robot"):
            engine.reconnect_robot("a")
        assert engine.agents["a"].robot == failed


@pytest.mark.asyncio
async def test_gui_metric_index_matches_full_journal_and_bounds_event_delta():
    from dataclasses import replace

    from robot_fleet.simulation.metrics import summarize

    source = scene(tasks=(Task("t", (3, 0), service_duration=1),))
    source = replace(
        source,
        config=replace(
            source.config, communication=replace(source.config.communication, packet_loss=0.5)
        ),
    )
    async with SimulationEngine(source) as engine:
        for _ in range(30):
            await engine.step()
        snapshot = engine.snapshot()
        expected = summarize(
            snapshot.time,
            snapshot.robots,
            snapshot.tasks,
            {r.id: r.battery for r in source.robots},
            engine.events,
            pending_messages=engine.network.pending,
        )
        assert engine.metrics() == expected
        assert expected.messages_sent > 0 and expected.messages_dropped > 0
        end, tail, omitted = engine.journal.tail_since(0, 5)
        assert tail == engine.events[-5:] and omitted == end - 5
        assert engine.journal.tail_since(end, 5) == (end, (), 0)
        await engine.step()
        new_end, tail, omitted = engine.journal.tail_since(end, 500)
        assert tail == engine.events[end:new_end] and omitted == 0
