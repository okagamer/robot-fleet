import asyncio
import json
from dataclasses import FrozenInstanceError

import pytest

from robot_fleet.models import (
    AuctionConfig,
    CommunicationConfig,
    Robot,
    RobotState,
    SimulationConfig,
    Task,
    TaskState,
)
from robot_fleet.models.events import EventKind
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenarios import Scenario, load_scenario


def configuration(**kwargs):
    return SimulationConfig(
        robot_speed=4,
        auction=AuctionConfig(
            bid_window=0.4,
            grant_timeout=0.5,
            lease_duration=3,
            renewal_margin=1,
            retry_delay=0.1,
            aging_interval=2,
        ),
        **kwargs,
    )


def scenario(*, tasks=None, robots=None, config=None, grid=None, actions=()):
    return Scenario(
        "m3-test",
        grid or GridMap(12, 8),
        config or configuration(),
        robots or (Robot("r1", (0, 0)), Robot("r2", (11, 0)), Robot("r3", (0, 7))),
        (
            Task("a", (2, 0), service_duration=0.3),
            Task("b", (10, 2), service_duration=0.5),
            Task("c", (3, 6), service_duration=0.4),
        )
        if tasks is None
        else tasks,
        actions,
    )


async def wait_for(engine, predicate, limit=500):
    for _ in range(limit):
        if predicate():
            return
        await engine.step()
    raise AssertionError("condition not reached within bounded ticks")


def events(engine, kind):
    return [event for event in engine.events if event.kind == kind]


@pytest.mark.asyncio
async def test_independent_actors_complete_real_auctions_and_execution():
    async with SimulationEngine(scenario()) as engine:
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert result.metrics.completed == 3
        assert result.metrics.total_distance == 9
        assert all(task.status == TaskState.COMPLETED for task in engine.snapshot().tasks)
        assert all(agent.robot.state == RobotState.IDLE for agent in engine.agents.values())
        assert (
            len(
                {
                    task.get_name()
                    for task in asyncio.all_tasks()
                    if task.get_name().startswith("robot:")
                }
            )
            == 3
        )
        for kind in (
            EventKind.AUCTION_STARTED,
            EventKind.BID_SUBMITTED,
            EventKind.BID_RECEIVED,
            EventKind.AUCTION_CLOSED,
            EventKind.TASK_AWARDED,
            EventKind.TASK_ACCEPTED,
            EventKind.TASK_STARTED,
            EventKind.TASK_COMPLETED,
            EventKind.ROBOT_MOVED,
        ):
            assert events(engine, kind)
        engine.assert_invariants()
        assert len(events(engine, EventKind.TASK_COMPLETED)) == 3
        assert [e.sequence for e in engine.events] == list(range(len(engine.events)))
        assert [e.timestamp for e in engine.events] == sorted(e.timestamp for e in engine.events)
        json.dumps(engine.snapshot().to_dict(), allow_nan=False)
        json.dumps(result.to_dict(), allow_nan=False)


@pytest.mark.asyncio
async def test_equal_cost_tie_chooses_lexicographic_robot_id():
    robots = (Robot("r2", (6, 0)), Robot("r1", (4, 0)), Robot("r3", (0, 7)))
    async with SimulationEngine(
        scenario(robots=robots, tasks=(Task("tie", (5, 1), service_duration=0.2),))
    ) as engine:
        result = await engine.run_until_complete(max_sim_time=20)
        assert result.status == RunStatus.COMPLETED
        assert events(engine, EventKind.TASK_ASSIGNED)[0].robot_id == "r1"


@pytest.mark.asyncio
async def test_pause_freezes_everything_and_step_retains_paused_mode():
    async with SimulationEngine(scenario()) as engine:
        engine.start()
        await engine.step()
        engine.pause()
        snapshot, history = engine.snapshot(), engine.events
        assert engine.clock.advance(100) == snapshot.time
        assert engine.network.pump() == 0
        done = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(done.set_result, None)
        await done
        assert engine.snapshot() == snapshot
        assert engine.events == history
        await engine.step()
        assert engine.clock.time == 0.2
        assert not engine.clock.running
        engine.start()
        await engine.step()
        assert engine.clock.running


@pytest.mark.asyncio
async def test_reset_recreates_agents_transport_rng_votes_and_runtime_inputs():
    async with SimulationEngine(scenario()) as engine:
        original_agents = tuple(engine.agents.values())
        initial = engine.snapshot()
        first = await engine.run_until_complete(max_sim_time=30)
        engine.network.set_packet_loss(1)
        engine.add_task(Task("extra", (7, 4), created_at=engine.clock.time))
        old_network, old_id = engine.network, engine.run_id
        await engine.reset()
        assert engine.run_id != old_id
        assert engine.clock.time == 0 and not engine.clock.running
        assert engine.snapshot().robots == initial.robots
        assert engine.snapshot().tasks == initial.tasks
        assert all(
            new is not old for new, old in zip(engine.agents.values(), original_agents, strict=True)
        )
        assert old_network.pending == 0
        assert engine.network.faults.packet_loss_probability == 0
        assert all(not agent.ownership.reservations for agent in engine.agents.values())
        assert all("extra" not in agent.tasks for agent in engine.agents.values())
        second = await engine.run_until_complete(max_sim_time=30)
        assert first.metrics == second.metrics


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [RobotState.MOVING, RobotState.WORKING])
async def test_owner_failure_stops_immediately_recovers_after_expiry_and_completes(stage):
    source = scenario(tasks=(Task("a", (2, 0), service_duration=5),))
    async with SimulationEngine(source) as engine:
        await wait_for(engine, lambda: any(a.robot.state == stage for a in engine.agents.values()))
        owner = next(a for a in engine.agents.values() if a.robot.state == stage)
        certificate = owner.ownership.ownership["a"].certificate
        engine.fail_robot(owner.robot.id)
        stopped = owner.robot
        assert stopped.state == RobotState.FAILED
        assert not owner.ownership.owns("a")
        while engine.clock.time + engine.clock.tick_duration < certificate.proposal.expires_at:
            await engine.step()
            assert all(not a.ownership.owns("a") for a in engine.agents.values())
            assert owner.robot.position == stopped.position
            assert owner.robot.battery == stopped.battery
        result = await engine.run_until_complete(max_sim_time=40)
        assert result.status == RunStatus.COMPLETED
        assert result.metrics.failed_tasks == 0
        assert result.metrics.reassignments == 1
        assert len(result.metrics.recoveries) == 1
        recovery = result.metrics.recoveries[0]
        assert recovery.new_robot != recovery.failed_robot
        assert recovery.reallocated_at >= certificate.proposal.expires_at
        assert events(engine, EventKind.TASK_REQUEUED)
        assert events(engine, EventKind.TASK_REALLOCATED)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["fail", "disconnect"])
async def test_restore_never_resumes_obsolete_commitment(fault):
    async with SimulationEngine(scenario(tasks=(Task("a", (5, 0), service_duration=3),))) as engine:
        await wait_for(
            engine, lambda: any(a.robot.state == RobotState.MOVING for a in engine.agents.values())
        )
        owner = next(a for a in engine.agents.values() if a.robot.state == RobotState.MOVING)
        if fault == "fail":
            engine.fail_robot(owner.robot.id)
        else:
            engine.disconnect_robot(owner.robot.id)
        position = owner.robot.position
        engine.restore_robot(owner.robot.id)
        assert owner.robot.state == RobotState.IDLE and owner.robot.current_task is None
        assert not owner.ownership.owns("a")
        await engine.step()
        assert owner.robot.position == position
        result = await engine.run_until_complete(max_sim_time=40)
        assert result.status == RunStatus.COMPLETED
        engine.assert_invariants()


@pytest.mark.asyncio
@pytest.mark.parametrize("robot_id", ["r1", "r2", "r3"])
async def test_no_indispensable_robot_including_auction_initiator(robot_id):
    async with SimulationEngine(
        scenario(tasks=(Task("a", (2, 0), service_duration=0.2),))
    ) as engine:
        await engine.step()  # An auction exists but has not settled.
        engine.fail_robot(robot_id)
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert result.metrics.failed_robots == 1
        assert events(engine, EventKind.TASK_ASSIGNED)[0].robot_id != robot_id


@pytest.mark.asyncio
async def test_total_packet_loss_is_bounded_and_cannot_fabricate_ownership():
    async with SimulationEngine(
        scenario(config=configuration(communication=CommunicationConfig(packet_loss=1)))
    ) as engine:
        result = await engine.run_until_complete(max_steps=30, max_sim_time=50)
        assert result.status == RunStatus.STEP_LIMIT
        assert result.steps == 30 and result.metrics.elapsed == 3
        assert result.metrics.completed == 0 and result.metrics.total_distance == 0
        assert result.metrics.messages_dropped > 0
        assert all(not a.ownership.owns(t) for a in engine.agents.values() for t in a.tasks)
        assert not engine.clock.running


@pytest.mark.asyncio
async def test_unreachable_and_low_battery_tasks_remain_waiting_without_infinite_loop():
    grid = GridMap(12, 8, frozenset({(5, y) for y in range(8)}))
    robots = (Robot("r1", (0, 0), battery=20), Robot("r2", (1, 0)), Robot("r3", (0, 7)))
    async with SimulationEngine(
        scenario(grid=grid, robots=robots, tasks=(Task("a", (8, 0)),))
    ) as engine:
        result = await engine.run_until_complete(max_sim_time=2.55)
        assert result.status == RunStatus.TIME_LIMIT
        assert result.metrics.elapsed == 2.5
        assert result.metrics.waiting == 1 and result.metrics.total_distance == 0
        assert result.metrics.bids == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(6))
async def test_seeded_latency_loss_runs_and_invariants(seed):
    config = configuration(
        seed=seed, communication=CommunicationConfig(latency=0.1, jitter=0.05, packet_loss=0.15)
    )
    async with SimulationEngine(scenario(config=config)) as engine:
        result = await engine.run_until_complete(max_sim_time=50)
        assert result.status == RunStatus.COMPLETED
        assert result.metrics.messages_dropped > 0
        engine.assert_invariants()


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(8))
async def test_adversarial_extreme_loss_retains_safety_and_finishes_at_horizon(seed):
    config = configuration(
        seed=seed, communication=CommunicationConfig(latency=0.2, jitter=0.1, packet_loss=0.6)
    )
    async with SimulationEngine(scenario(config=config)) as engine:
        result = await engine.run_until_complete(max_sim_time=12)
        assert result.status in {RunStatus.COMPLETED, RunStatus.TIME_LIMIT}
        assert result.metrics.elapsed <= 12
        engine.assert_invariants()


@pytest.mark.asyncio
async def test_runtime_arrival_seeds_one_local_replica_then_messages_discover_it():
    async with SimulationEngine(scenario(tasks=())) as engine:
        engine.add_task(Task("dynamic", (3, 2), service_duration=0.2), robot_id="r1")
        assert "dynamic" in engine.agents["r1"].tasks
        assert "dynamic" not in engine.agents["r2"].tasks
        engine.network.set_packet_loss(1)
        await engine.step()
        assert "dynamic" not in engine.agents["r2"].tasks
        engine.network.set_packet_loss(0)
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert all("dynamic" in a.tasks for a in engine.agents.values())
        with pytest.raises(ValueError):
            engine.add_task(Task("dynamic", (3, 2)))


@pytest.mark.asyncio
async def test_future_task_arrival_prevents_early_completion():
    action = ScheduledAction(
        2,
        ActionKind.TASK_ARRIVAL,
        "r2",
        task=Task("future", (10, 2), created_at=2, service_duration=0.2),
    )
    async with SimulationEngine(scenario(tasks=(), actions=(action,))) as engine:
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert result.metrics.elapsed > 2
        assert events(engine, EventKind.TASK_CREATED)[0].timestamp == 2


@pytest.mark.asyncio
async def test_obstacle_replanning_never_moves_into_new_obstacle():
    async with SimulationEngine(
        scenario(tasks=(Task("a", (5, 0), service_duration=0.2),))
    ) as engine:
        await wait_for(
            engine, lambda: any(a.robot.state == RobotState.MOVING for a in engine.agents.values())
        )
        actor = next(a for a in engine.agents.values() if a.robot.state == RobotState.MOVING)
        blocked = actor.robot.route[0]
        engine.schedule(
            ScheduledAction(engine.clock.time, ActionKind.OBSTACLE_ADD, position=blocked)
        )
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert events(engine, EventKind.ROUTE_REPLANNED)
        assert actor.robot.travelled_distance == 7
        assert all(
            (dict(e.details)["x"], dict(e.details)["y"]) != blocked
            for e in events(engine, EventKind.ROBOT_MOVED)
        )


@pytest.mark.asyncio
async def test_blocked_destination_releases_and_recovers_after_map_restoration():
    async with SimulationEngine(
        scenario(tasks=(Task("a", (5, 0), service_duration=0.2),))
    ) as engine:
        await wait_for(
            engine, lambda: any(a.robot.state == RobotState.MOVING for a in engine.agents.values())
        )
        engine.schedule(
            ScheduledAction(engine.clock.time, ActionKind.OBSTACLE_ADD, position=(5, 0))
        )
        engine.schedule(ScheduledAction(4, ActionKind.OBSTACLE_REMOVE, position=(5, 0)))
        result = await engine.run_until_complete(max_sim_time=30)
        assert result.status == RunStatus.COMPLETED
        assert events(engine, EventKind.ROUTE_UNREACHABLE)
        assert events(engine, EventKind.TASK_RELEASED)
        assert result.metrics.failed_tasks == 0


@pytest.mark.asyncio
async def test_single_robot_service_time_distance_and_exact_energy_accounting():
    duration = 0.25
    async with SimulationEngine(
        scenario(
            robots=(Robot("r1", (0, 0)),), tasks=(Task("a", (2, 0), service_duration=duration),)
        )
    ) as engine:
        result = await engine.run_until_complete(max_sim_time=20)
        assert result.status == RunStatus.COMPLETED
        task = engine.snapshot().tasks[0]
        assert task.completed_at - task.started_at >= duration
        assert result.metrics.total_distance == 2
        expected = 2 * 0.5 + duration * 0.1 + result.metrics.elapsed * 0.01
        assert result.metrics.total_energy_consumed == pytest.approx(expected, abs=1e-9)
        assert result.metrics.makespan == task.completed_at
        assert result.metrics.average_completion_time == task.completed_at
        assert result.metrics.average_waiting_time == task.assigned_at


@pytest.mark.asyncio
async def test_idle_depletion_is_atomic_failure_not_invalid_battery_model():
    async with SimulationEngine(
        scenario(robots=(Robot("r1", (0, 0), battery=0.002),), tasks=(Task("a", (2, 0)),))
    ) as engine:
        result = await engine.run_until_complete(max_steps=5)
        assert result.metrics.failed_robots == 1
        assert engine.snapshot().robots[0].battery == 0
        assert events(engine, EventKind.ROBOT_FAILED)
        with pytest.raises(ValueError):
            engine.restore_robot("r1")  # No free recharge in M3.


@pytest.mark.asyncio
async def test_late_bid_cannot_change_closed_winner():
    async with SimulationEngine(scenario(tasks=(Task("a", (2, 0), service_duration=1),))) as engine:
        engine.start()
        await wait_for(engine, lambda: bool(events(engine, EventKind.TASK_AWARDED)))
        award = events(engine, EventKind.TASK_AWARDED)[0]
        before = len(events(engine, EventKind.BID_RECEIVED))
        await engine.agents["r3"].ownership.bid("a", 0, epoch=dict(award.details)["epoch"])
        result = await engine.run_until_complete(max_sim_time=20)
        assert result.status == RunStatus.COMPLETED
        assert len(events(engine, EventKind.BID_RECEIVED)) == before
        assert events(engine, EventKind.TASK_ASSIGNED)[0].robot_id == dict(award.details)["winner"]


@pytest.mark.asyncio
async def test_concurrent_proposers_are_fenced_and_cannot_double_execute():
    async with SimulationEngine(scenario(tasks=(Task("a", (2, 0), service_duration=1),))) as engine:
        engine.start()
        await engine.agents["r1"].ownership.award("a", "r2")
        await engine.agents["r3"].ownership.award("a", "r1")
        result = await engine.run_until_complete(max_sim_time=40)
        assert result.status == RunStatus.COMPLETED
        assert len(events(engine, EventKind.TASK_COMPLETED)) == 1
        engine.assert_invariants()


@pytest.mark.asyncio
async def test_speed_does_not_change_simulation_or_seeded_event_sequence():
    async def run(speed):
        config = configuration(
            speed=speed, seed=7, communication=CommunicationConfig(packet_loss=0.1)
        )
        async with SimulationEngine(scenario(config=config)) as engine:
            result = await engine.run_until_complete(max_sim_time=40)
            return result, engine.snapshot(), engine.events

    assert await run(1) == await run(50)


@pytest.mark.asyncio
@pytest.mark.parametrize("path,elapsed", [("m3_demo.json", 78.1), ("m3_failure_demo.json", 99.1)])
async def test_five_robot_ten_task_demo_with_actual_failure_recovery(path, elapsed):
    async with SimulationEngine(load_scenario(f"examples/scenarios/{path}")) as engine:
        result = await engine.run_until_complete(max_sim_time=240)
        assert result.status == RunStatus.COMPLETED
        assert result.metrics.completed == result.metrics.tasks_total == 10
        assert result.metrics.elapsed == elapsed
        assert result.metrics.lease_renewals > 0
        if "failure" in path:
            assert result.metrics.reassignments == 1
            recovery = result.metrics.recoveries[0]
            assert recovery.failed_at == 12 and recovery.reallocated_at == 21
            assert recovery.failed_robot == "r3" and recovery.new_robot == "r1"
            assert events(engine, EventKind.ROBOT_RESTORED)[0].timestamp == 55


@pytest.mark.asyncio
async def test_empty_scenario_completes_without_advancing_and_snapshot_is_immutable():
    async with SimulationEngine(Scenario("empty", GridMap(2, 2), SimulationConfig())) as engine:
        result = await engine.run_until_complete()
        assert result.status == RunStatus.COMPLETED and result.steps == 0
        assert result.metrics.average_waiting_time is None
        assert result.metrics.average_completion_time is None
        with pytest.raises(FrozenInstanceError):
            engine.snapshot().time = 1


@pytest.mark.asyncio
async def test_shutdown_and_reset_leave_no_background_actors_or_old_messages():
    engine = SimulationEngine(scenario())
    await engine.step()
    await engine.close()
    await engine.close()
    assert not any(task.get_name().startswith("robot:") for task in asyncio.all_tasks())
    assert engine.network.pending == 0
    with pytest.raises(ValueError):
        await engine.step()
    await engine.reset()
    assert not engine.clock.running and engine.clock.time == 0
    await engine.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [{"max_steps": 0}, {"max_steps": True}, {"max_sim_time": 0}, {"max_sim_time": float("inf")}],
)
async def test_invalid_bounds_are_rejected(kwargs):
    async with SimulationEngine(scenario()) as engine:
        with pytest.raises(ValueError):
            await engine.run_until_complete(**kwargs)


@pytest.mark.asyncio
async def test_invalid_runtime_commands_do_not_mutate_world():
    async with SimulationEngine(scenario()) as engine:
        initial = engine.snapshot()
        with pytest.raises(ValueError):
            engine.fail_robot("unknown")
        with pytest.raises(ValueError):
            engine.add_task(Task("a", (4, 4)))
        with pytest.raises(ValueError):
            engine.schedule(ScheduledAction(1, ActionKind.DISCONNECT, "unknown"))
        assert engine.snapshot() == initial
