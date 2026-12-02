from collections import deque

import pytest

from robot_fleet.communication.channel import Endpoint, SendReceipt
from robot_fleet.models import Robot, Task
from robot_fleet.simulation import VirtualClock
from robot_fleet.task_allocation.ownership import OwnershipNode


class TestEndpointAdapter:
    """Test-only alternate endpoint; no SimulatedNetwork or ownership logic."""

    __test__ = False

    def __init__(self):
        self.robot_id = "r1"
        self.connected = True
        self.inbox = deque()
        self.outbox = []

    @property
    def pending(self):
        return len(self.inbox)

    async def send(self, message):
        self.outbox.append(message)
        return SendReceipt(message.message_id)

    def peek(self):
        return tuple(self.inbox)

    def receive_nowait(self):
        return self.inbox.popleft() if self.inbox else None

    async def receive(self):
        message = self.receive_nowait()
        if message is None:
            raise RuntimeError("test adapter has no queued message")
        return message


@pytest.mark.asyncio
async def test_ownership_logic_runs_against_an_alternate_endpoint():
    endpoint = TestEndpointAdapter()
    assert isinstance(endpoint, Endpoint)
    clock = VirtualClock()
    clock.start()
    node = OwnershipNode(Robot("r1", (0, 0)), endpoint, clock, ("r1",))
    await node.announce(Task("t1", (5, 5)))
    await node.bid("t1", 1)
    await node.award("t1")
    assert node.owns("t1")
    assert len(endpoint.outbox) >= 4
    await node.release("t1")
    assert not node.owns("t1")
