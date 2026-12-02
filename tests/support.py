"""Test-only message scheduling; deliberately contains no ownership decisions."""

from robot_fleet.communication import FaultConfig, SimulatedNetwork
from robot_fleet.models import Robot, Task
from robot_fleet.simulation import VirtualClock
from robot_fleet.task_allocation.ownership import OwnershipConfig, OwnershipNode


class CoordinationHarness:
    def __init__(self, faults=None, config=None, members=("r1", "r2", "r3")):
        self.clock = VirtualClock()
        self.clock.start()
        self.network = SimulatedNetwork(self.clock, faults or FaultConfig())
        self.nodes = {
            robot_id: OwnershipNode(
                Robot(robot_id, (i, 0)),
                self.network.register(robot_id, (i, 0)),
                self.clock,
                members,
                config=config or OwnershipConfig(),
            )
            for i, robot_id in enumerate(members)
        }

    def assert_safe(self):
        tasks = {t for node in self.nodes.values() for t in node.ownership}
        for task in tasks:
            assert sum(node.owns(task) for node in self.nodes.values()) <= 1
        for node in self.nodes.values():
            assert sum(node.owns(task) for task in tasks) <= 1

    async def flush(self):
        for _ in range(64):
            delivered = self.network.pump()
            processed = 0
            for node in self.nodes.values():
                processed += await node.process_inbox()
                self.assert_safe()
            if delivered + processed == 0:
                return
        raise AssertionError("unbounded message cascade")

    async def advance(self, ticks=1, *, maintain=True):
        for _ in range(ticks):
            self.clock.advance()
            if maintain:
                for node in self.nodes.values():
                    await node.tick()
                    self.assert_safe()
            await self.flush()

    async def discover(self, task=None):
        message = await self.nodes["r1"].announce(task or Task("t1", (5, 5)))
        await self.flush()
        return message

    async def establish(self, owner="r2"):
        await self.discover()
        for _ in range(20):
            if all("t1" in n.tasks for n in self.nodes.values()):
                break
            await self.advance()
        award = await self.nodes["r1"].award("t1", owner)
        await self.flush()
        for _ in range(30):
            if self.nodes[owner].owns("t1"):
                return award
            await self.advance()
        raise AssertionError("ownership not established")
