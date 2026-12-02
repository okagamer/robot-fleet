import asyncio
from dataclasses import replace

import pytest

from robot_fleet.models import CommunicationConfig, Robot, RobotState, Task
from robot_fleet.models.events import EventKind
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from tests.integration.test_m3_engine import configuration, events, scenario, wait_for


@pytest.mark.asyncio
async def test_minority_partition_stops_work_at_expiry_and_majority_recovers():
    async with SimulationEngine(scenario(tasks=(Task("a", (2, 0), service_duration=8),))) as engine:
        await wait_for(
            engine, lambda: any(a.robot.state == RobotState.MOVING for a in engine.agents.values())
        )
        owner = next(a for a in engine.agents.values() if a.robot.state == RobotState.MOVING)
        await engine.step()  # Final ownership sync reaches voters before partition.
        expiry = owner.ownership.ownership["a"].certificate.proposal.expires_at
        peers = [robot_id for robot_id in engine.agents if robot_id != owner.robot.id]
        for peer in peers:
            engine.network.block_link(owner.robot.id, peer)
        while engine.clock.time < expiry:
            await engine.step()
        stopped = owner.robot.position
        assert not owner.ownership.owns("a")
        for _ in range(20):
            await engine.step()
            assert owner.robot.position == stopped
        for peer in peers:
            engine.network.restore_link(owner.robot.id, peer)
        result = await engine.run_until_complete(max_sim_time=40)
        assert result.status == RunStatus.COMPLETED
        assert result.metrics.reassignments == 1
        assert len(events(engine, EventKind.TASK_COMPLETED)) == 1
        assert events(engine, EventKind.TASK_COMPLETED)[0].robot_id != owner.robot.id
        engine.assert_invariants()


@pytest.mark.asyncio
async def test_radius_partition_has_no_hidden_reliable_task_assignment():
    async with SimulationEngine(
        scenario(config=configuration(communication=CommunicationConfig(radius=0)))
    ) as engine:
        result = await engine.run_until_complete(max_sim_time=3)
        assert result.status == RunStatus.TIME_LIMIT
        assert result.metrics.total_distance == 0
        assert result.metrics.completed == 0
        assert any(dict(event.details).get("reason") == "OUT_OF_RANGE" for event in engine.events)


@pytest.mark.asyncio
async def test_scheduled_disconnect_reconnect_and_link_faults_use_virtual_boundaries():
    actions = (
        ScheduledAction(0.5, ActionKind.DISCONNECT, "r1"),
        ScheduledAction(1.1, ActionKind.LINK_BLOCK, "r2", "r3"),
        ScheduledAction(2.0, ActionKind.LINK_RESTORE, "r2", "r3"),
        ScheduledAction(4, ActionKind.RECONNECT, "r1"),
    )
    async with SimulationEngine(scenario(actions=actions)) as engine:
        result = await engine.run_until_complete(max_sim_time=40)
        assert result.status == RunStatus.COMPLETED
        assert events(engine, EventKind.LINK_DOWN)[0].timestamp == 1.1
        assert events(engine, EventKind.LINK_RESTORED)[0].timestamp == 2
        assert events(engine, EventKind.ROBOT_RESTORED)[0].timestamp == 4


@pytest.mark.asyncio
async def test_priority_orders_bids_and_finite_low_priority_work_finishes():
    tasks = (
        Task("a-low", (2, 0), priority=0, service_duration=0.2),
        Task("z-high", (10, 2), priority=5, service_duration=0.2),
    )
    async with SimulationEngine(scenario(tasks=tasks)) as engine:
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert events(engine, EventKind.TASK_ASSIGNED)[0].task_id == "z-high"
        assert result.metrics.completed == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("costs", [(0.2, 0.5, 2), (2, 0.5, 0.2), (0.5, 0.2, 2)])
async def test_bid_revisions_take_minimum_received_cost_independent_of_order(costs):
    async with SimulationEngine(
        scenario(tasks=(Task("a", (2, 0), service_duration=0.2),))
    ) as engine:
        await engine.step()
        engine.start()
        for cost in costs:
            await engine.agents["r2"].ownership.bid("a", cost, epoch=1)
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert events(engine, EventKind.TASK_ASSIGNED)[0].robot_id == "r2"


@pytest.mark.asyncio
async def test_energy_infeasible_nearest_robot_neither_bids_nor_accepts():
    robots = (Robot("r1", (0, 0), battery=20), Robot("r2", (11, 0)), Robot("r3", (0, 7)))
    async with SimulationEngine(
        scenario(robots=robots, tasks=(Task("a", (2, 0), service_duration=0.2),))
    ) as engine:
        engine.start()
        await engine.agents["r2"].ownership.award("a", "r1")
        for _ in range(10):
            await engine.step()
        assert not engine.agents["r1"].ownership.owns("a")
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert not any(e.robot_id == "r1" for e in events(engine, EventKind.BID_SUBMITTED))
        assert events(engine, EventKind.TASK_ASSIGNED)[0].robot_id != "r1"


@pytest.mark.asyncio
@pytest.mark.parametrize("speed", [0.5, 1, 4, 30])
async def test_fractional_and_multicell_speed_never_overshoots_goal(speed):
    config = replace(configuration(), robot_speed=speed)
    async with SimulationEngine(
        scenario(
            config=config,
            robots=(Robot("r1", (0, 0)),),
            tasks=(Task("a", (2, 0), service_duration=0.25),),
        )
    ) as engine:
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert engine.snapshot().robots[0].position == (2, 0)
        assert result.metrics.total_distance == 2
        task = engine.snapshot().tasks[0]
        assert task.started_at - task.assigned_at >= 2 / speed - 1e-10
        assert task.completed_at - task.started_at >= 0.25


@pytest.mark.asyncio
async def test_cancelling_a_run_then_closing_has_no_actor_leaks():
    engine = SimulationEngine(scenario())
    runner = asyncio.create_task(engine.run_until_complete())
    ready = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(ready.set_result, None)
    await ready
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner
    await engine.close()
    assert not any(task.get_name().startswith("robot:") for task in asyncio.all_tasks())


@pytest.mark.asyncio
async def test_future_duplicate_ids_past_schedules_and_occupied_obstacles_are_rejected():
    async with SimulationEngine(scenario()) as engine:
        engine.schedule(
            ScheduledAction(2, ActionKind.TASK_ARRIVAL, task=Task("future", (4, 4), created_at=2))
        )
        with pytest.raises(ValueError):
            engine.add_task(Task("future", (4, 4)))
        await engine.step()
        with pytest.raises(ValueError):
            engine.schedule(ScheduledAction(0, ActionKind.ROBOT_FAILURE, "r1"))
        engine.schedule(
            ScheduledAction(engine.clock.time, ActionKind.OBSTACLE_ADD, position=(0, 0))
        )
        with pytest.raises(ValueError, match="under a robot"):
            await engine.step()
        assert engine.grid.revision == 0


@pytest.mark.asyncio
async def test_fixed_membership_is_immutable_for_a_run():
    async with SimulationEngine(scenario()) as engine:
        with pytest.raises(TypeError):
            engine.agents["new"] = engine.agents["r1"]
        assert all(agent.members == ("r1", "r2", "r3") for agent in engine.agents.values())
