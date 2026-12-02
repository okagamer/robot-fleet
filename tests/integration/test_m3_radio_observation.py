from dataclasses import replace

import pytest

from robot_fleet.communication import Message, MessageType
from robot_fleet.communication.messages import AnnouncementPayload
from robot_fleet.models import CommunicationConfig, Robot, RobotState, Task
from robot_fleet.models.events import EventKind
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from tests.integration.test_m3_engine import configuration, events, scenario, wait_for


@pytest.mark.asyncio
async def test_send_time_range_uses_actual_pose_after_multicell_execution():
    config = replace(configuration(communication=CommunicationConfig(radius=2.5)), robot_speed=20)
    robots = (Robot("r1", (0, 0)), Robot("r2", (1, 0)), Robot("r3", (4, 0)))
    source = scenario(
        config=config, robots=robots, tasks=(Task("a", (3, 0), service_duration=0.2),)
    )
    async with SimulationEngine(source) as engine:
        await wait_for(engine, lambda: engine.agents["r2"].robot.state == RobotState.WORKING)
        at = engine.clock.time
        sends = [
            event
            for event in events(engine, EventKind.MESSAGE_SENT)
            if event.timestamp == at
            and dict(event.details).get("sender_id") == "r2"
            and dict(event.details).get("message_type") == "OWNERSHIP_SYNC"
        ]
        to_r3 = next(event for event in sends if dict(event.details)["recipient_id"] == "r3")
        message_id = dict(to_r3.details)["message_id"]
        assert not any(
            dict(event.details).get("message_id") == message_id
            and dict(event.details).get("recipient_id") == "r3"
            for event in events(engine, EventKind.MESSAGE_DROPPED)
        )
        assert any(
            dict(event.details).get("message_id") == message_id
            and dict(event.details).get("recipient_id") == "r1"
            and dict(event.details).get("reason") == "OUT_OF_RANGE"
            for event in events(engine, EventKind.MESSAGE_DROPPED)
        )
        await engine.step()
        assert engine.agents["r3"].ownership.valid_owner("a") == "r2"
        assert (await engine.run_until_complete(max_sim_time=20)).status == RunStatus.COMPLETED


@pytest.mark.asyncio
async def test_rejected_conflicting_metadata_does_not_enter_actor_bid_policy():
    async with SimulationEngine(
        scenario(tasks=(Task("a", (2, 0), service_duration=0.2),))
    ) as engine:
        engine.start()
        bad = Task("a", (8, 0), priority=100, service_duration=0.2)
        await engine.agents["r1"].ownership.handle(
            Message(
                "conflict",
                "r3",
                "r1",
                MessageType.TASK_ANNOUNCEMENT,
                0,
                AnnouncementPayload(bad, 99, 2),
                run_id=engine.run_id,
            )
        )
        result = await engine.run_until_complete(max_sim_time=20)
        assert result.status == RunStatus.COMPLETED
        assert not any(
            dict(event.details).get("epoch") == 99
            for event in events(engine, EventKind.BID_SUBMITTED)
        )
        assert engine.snapshot().tasks[0].position == (2, 0)
