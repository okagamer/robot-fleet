import pytest

from robot_fleet.models import Task
from robot_fleet.models.events import EventKind
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from tests.integration.test_m3_engine import configuration, events, scenario


@pytest.mark.asyncio
async def test_new_assignment_at_restoration_timestamp_is_not_mistaken_for_old_work(fleet):
    await fleet.discover()
    candidate = fleet.nodes["r2"]
    candidate.suspend_execution()  # No old commitment existed.
    await fleet.nodes["r1"].award("t1", "r2")
    await fleet.flush()
    assert candidate.ownership["t1"].certificate.proposal.issued_at == 0
    assert candidate.owns("t1")


@pytest.mark.asyncio
async def test_old_certificate_issued_at_failure_timestamp_is_still_abandoned(fleet):
    await fleet.establish()
    candidate = fleet.nodes["r2"]
    assert candidate.ownership["t1"].certificate.proposal.issued_at == fleet.clock.time == 0
    candidate.suspend_execution()
    assert not candidate.owns("t1")


@pytest.mark.asyncio
async def test_failure_restore_at_auction_boundary_does_not_waste_fresh_lease():
    actions = (
        ScheduledAction(0.4, ActionKind.ROBOT_FAILURE, "r1"),
        ScheduledAction(0.4, ActionKind.ROBOT_RESTORE, "r1"),
    )
    async with SimulationEngine(
        scenario(
            config=configuration(),
            tasks=(Task("a", (2, 0), service_duration=0.2),),
            actions=actions,
        )
    ) as engine:
        result = await engine.run_until_complete(max_sim_time=3)
        assert result.status == RunStatus.COMPLETED
        assert result.metrics.completed == 1
        assert events(engine, EventKind.TASK_COMPLETED)[0].robot_id == "r1"


@pytest.mark.asyncio
async def test_observer_prefers_execution_owner_timestamps_over_late_peer_observations():
    async with SimulationEngine(scenario(tasks=(Task("a", (2, 0), service_duration=1),))) as engine:
        engine.disconnect_robot("r3")
        result = await engine.run_until_complete(max_sim_time=20)
        assert result.status == RunStatus.COMPLETED
        owner_id = events(engine, EventKind.TASK_COMPLETED)[0].robot_id
        owner = engine.agents[owner_id]
        executed = owner.tasks["a"]
        engine.restore_robot("r3")
        engine.start()
        await owner.ownership.synchronize()
        await engine.step()
        assert engine.agents["r3"].tasks["a"].started_at > executed.started_at
        assert engine.snapshot().tasks[0] == executed
