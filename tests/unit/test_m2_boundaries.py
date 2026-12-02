import pytest

from robot_fleet.communication import SimulatedNetwork
from robot_fleet.communication.channel import Transport
from robot_fleet.communication.liveness import PeerDirectory
from robot_fleet.models import Task
from robot_fleet.simulation import VirtualClock
from robot_fleet.task_allocation.ownership import OwnershipNode


def test_invalid_constructor_configs_are_not_silently_defaulted():
    with pytest.raises(ValueError):
        SimulatedNetwork(VirtualClock(), {})
    with pytest.raises(ValueError):
        SimulatedNetwork(None)
    with pytest.raises(ValueError):
        PeerDirectory("r1", ("r1", "r2"), {})


@pytest.mark.asyncio
async def test_transport_structural_interface_and_membership_validation(fleet):
    assert isinstance(fleet.network, Transport)
    node = fleet.nodes["r1"]
    for config in ({}, "wrong"):
        with pytest.raises(ValueError):
            OwnershipNode(node.robot, node.endpoint, fleet.clock, ("r1", "r2", "r3"), config=config)
    for members in ((), ("r2", "r3"), ("r3", "r1"), ("r1", "r1")):
        with pytest.raises(ValueError):
            OwnershipNode(node.robot, node.endpoint, fleet.clock, members)


@pytest.mark.asyncio
async def test_pause_prevents_local_loopback_from_creating_ownership(fleet):
    await fleet.discover()
    fleet.clock.pause()
    with pytest.raises(ValueError):
        await fleet.nodes["r1"].award("t1", "r1")
    with pytest.raises(ValueError):
        await fleet.nodes["r1"].announce(Task("t2", (6, 5)))
    assert "t2" not in fleet.nodes["r1"].tasks
    assert all(n.valid_owner("t1") is None for n in fleet.nodes.values())
    fleet.clock.start()
    await fleet.nodes["r1"].award("t1", "r1")
    await fleet.flush()
    assert fleet.nodes["r1"].owns("t1")
