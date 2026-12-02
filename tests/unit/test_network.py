import asyncio
from dataclasses import replace

import pytest

from robot_fleet.communication import (
    DropReason,
    Endpoint,
    EndpointClosed,
    EndpointOffline,
    FaultConfig,
    Message,
    MessageType,
    SimulatedNetwork,
)
from robot_fleet.communication.messages import StatusPayload
from robot_fleet.models import EventKind, RobotState
from robot_fleet.simulation import VirtualClock


def heartbeat(message_id="m", sender="r1", recipient="r2", timestamp=0):
    return Message(
        message_id,
        sender,
        recipient,
        MessageType.HEARTBEAT,
        timestamp,
        StatusPayload((0, 0), RobotState.IDLE),
    )


def reasons(network):
    return [dict(e.details)["reason"] for e in network.events if "reason" in dict(e.details)]


@pytest.mark.asyncio
async def test_direct_zero_latency_and_independent_mailboxes(fleet):
    endpoints = [n.endpoint for n in fleet.nodes.values()]
    assert isinstance(endpoints[0], Endpoint)
    message = heartbeat()
    receipt = await endpoints[0].send(message)
    assert receipt.queued == 1
    assert endpoints[1].pending == 0  # Sending does not secretly process/deliver.
    assert fleet.network.pump() == 1
    assert endpoints[0].pending == endpoints[2].pending == 0
    assert endpoints[1].peek() == (message,) and endpoints[1].pending == 1
    assert endpoints[1].receive_nowait() == message
    assert endpoints[1].receive_nowait() is None
    assert [e.kind for e in fleet.network.events][-2:] == [
        EventKind.MESSAGE_SENT,
        EventKind.MESSAGE_DELIVERED,
    ]


@pytest.mark.asyncio
async def test_broadcast_sorted_copies_no_self_echo(fleet):
    message = heartbeat(recipient=None)
    receipt = await fleet.nodes["r1"].endpoint.send(message)
    assert receipt.queued == 2
    assert fleet.network.pump() == 2
    delivered = [
        dict(e.details)["recipient_id"]
        for e in fleet.network.events
        if e.kind == EventKind.MESSAGE_DELIVERED
    ]
    assert delivered == ["r2", "r3"]
    assert fleet.nodes["r1"].endpoint.pending == 0
    assert fleet.nodes["r2"].endpoint.receive_nowait() == message
    assert fleet.nodes["r3"].endpoint.receive_nowait() == message


@pytest.mark.asyncio
async def test_latency_boundaries_pause_and_speed():
    clock = VirtualClock()
    network = SimulatedNetwork(clock, FaultConfig(min_latency=0.2, max_latency=0.2))
    a, b = network.register("r1", (0, 0)), network.register("r2", (1, 0))
    clock.start()
    clock.advance()  # Send at 0.1, due exactly 0.3 (not floating 0.30000000000000004).
    await a.send(heartbeat(timestamp=0.1))
    clock.advance()
    assert network.pump() == 0
    clock.pause()
    clock.advance(100)
    assert clock.time == 0.2 and network.pump() == 0
    clock.set_speed(100)
    clock.start()
    clock.advance()
    assert clock.time == 0.3 and network.pump() == 1
    assert (await b.receive()).message_id == "m"
    await network.close()


@pytest.mark.asyncio
async def test_equal_deadline_fifo_and_explicit_duplicate(fleet):
    endpoint = fleet.nodes["r1"].endpoint
    for message_id in ("z", "a", "a", "b"):
        await endpoint.send(heartbeat(message_id))
    assert fleet.network.pump() == 4
    receiver = fleet.nodes["r2"].endpoint
    assert [receiver.receive_nowait().message_id for _ in range(4)] == ["z", "a", "a", "b"]


@pytest.mark.asyncio
async def test_latency_can_reorder_messages(fleet):
    network = fleet.network
    network.set_latency(1, 1)
    await fleet.nodes["r1"].endpoint.send(heartbeat("slow"))
    network.set_latency(0, 0)
    await fleet.nodes["r1"].endpoint.send(heartbeat("fast"))
    assert network.pump() == 1
    assert fleet.nodes["r2"].endpoint.receive_nowait().message_id == "fast"
    fleet.clock.advance(10)
    assert network.pump() == 1
    assert fleet.nodes["r2"].endpoint.receive_nowait().message_id == "slow"


@pytest.mark.asyncio
async def test_all_packets_lost(fleet):
    fleet.network.set_packet_loss(1)
    receipt = await fleet.nodes["r1"].endpoint.send(heartbeat(recipient=None))
    assert receipt.dropped == 2 and receipt.queued == 0
    assert fleet.network.pump() == 0
    assert reasons(fleet.network) == [DropReason.PACKET_LOSS] * 2


async def trace(seed):
    clock = VirtualClock()
    clock.start()
    network = SimulatedNetwork(clock, FaultConfig(0.4, 0.1, 0.8, random_seed=seed))
    sender = network.register("r1", (0, 0))
    network.register("r2", (1, 0))
    for i in range(40):
        await sender.send(heartbeat(str(i)))
    clock.advance(10)
    network.pump()
    events = network.events
    await network.close()
    return events


@pytest.mark.asyncio
async def test_seeded_loss_latency_reproducibility():
    first, second, different = await trace(42), await trace(42), await trace(43)
    assert first == second and first != different
    dropped = sum(e.kind == EventKind.MESSAGE_DROPPED for e in first)
    delivered = sum(e.kind == EventKind.MESSAGE_DELIVERED for e in first)
    assert 0 < dropped < 40 and delivered + dropped == 40


@pytest.mark.asyncio
async def test_recipient_sender_offline_reconnect_and_state(fleet):
    sender, receiver = fleet.nodes["r1"].endpoint, fleet.nodes["r2"].endpoint
    fleet.network.disconnect_robot("r2")
    assert (await sender.send(heartbeat())).dropped == 1
    assert reasons(fleet.network)[-1] == DropReason.RECIPIENT_OFFLINE
    fleet.network.reconnect_robot("r2")
    fleet.network.disconnect_robot("r1")
    assert (await sender.send(heartbeat())).rejected == 1
    assert reasons(fleet.network)[-1] == DropReason.SENDER_OFFLINE
    fleet.network.reconnect_robot("r1")
    assert (await sender.send(heartbeat())).queued == 1
    fleet.network.pump()
    assert receiver.receive_nowait() is not None
    fleet.network.set_robot_state("r2", RobotState.FAILED)
    assert (await sender.send(heartbeat())).dropped == 1
    fleet.network.disconnect_robot("r2")
    fleet.network.reconnect_robot("r2")
    assert not receiver.connected
    assert fleet.network.events[-1].kind == EventKind.ROBOT_DISCONNECTED
    fleet.network.set_robot_state("r2", RobotState.IDLE)
    assert receiver.connected


@pytest.mark.asyncio
async def test_range_checks_at_send_and_delivery(fleet):
    fleet.network.faults = FaultConfig(communication_range=1, min_latency=0.2, max_latency=0.2)
    sender = fleet.nodes["r1"].endpoint
    assert (await sender.send(heartbeat(recipient="r3"))).dropped == 1
    assert reasons(fleet.network)[-1] == DropReason.OUT_OF_RANGE
    assert (await sender.send(heartbeat())).queued == 1
    fleet.network.update_position("r2", (10, 0))
    fleet.clock.advance(2)
    assert fleet.network.pump() == 0
    assert reasons(fleet.network)[-1] == DropReason.OUT_OF_RANGE


@pytest.mark.asyncio
async def test_link_blocking_is_bidirectional_and_pending_copies_are_purged(fleet):
    network = fleet.network
    network.set_latency(1, 1)
    await fleet.nodes["r1"].endpoint.send(heartbeat())
    network.block_link("r1", "r2")
    assert network.pending == 0
    assert (
        await fleet.nodes["r2"].endpoint.send(heartbeat(sender="r2", recipient="r1"))
    ).dropped == 1
    assert reasons(network)[-1] == DropReason.LINK_BLOCKED
    network.restore_link("r2", "r1")
    assert (await fleet.nodes["r1"].endpoint.send(heartbeat())).queued == 1
    fleet.clock.advance(10)
    assert network.pump() == 1
    assert EventKind.LINK_RESTORED in [e.kind for e in network.events]


@pytest.mark.asyncio
async def test_in_flight_messages_do_not_cross_disconnect_reconnect(fleet):
    fleet.network.set_latency(1, 1)
    await fleet.nodes["r1"].endpoint.send(heartbeat())
    fleet.network.disconnect_robot("r2")
    fleet.network.reconnect_robot("r2")
    fleet.clock.advance(20)
    assert fleet.network.pump() == 0
    assert DropReason.RECIPIENT_OFFLINE in reasons(fleet.network)


@pytest.mark.asyncio
async def test_backpressure_invalid_recipient_sender_and_run(fleet):
    network = fleet.network
    sender = fleet.nodes["r1"].endpoint
    network.faults = FaultConfig(pending_capacity=1, mailbox_capacity=1)
    assert (await sender.send(heartbeat("first"))).queued == 1
    assert (await sender.send(heartbeat("second"))).rejected == 1
    assert reasons(network)[-1] == DropReason.NETWORK_QUEUE_FULL
    network.pump()
    await sender.send(heartbeat("third"))
    network.pump()
    assert reasons(network)[-1] == DropReason.MAILBOX_FULL
    assert (await sender.send(heartbeat(recipient="unknown"))).rejected == 1
    assert reasons(network)[-1] == DropReason.INVALID_RECIPIENT
    assert (await sender.send(heartbeat(sender="r2"))).rejected == 1
    assert reasons(network)[-1] == DropReason.WRONG_SENDER
    assert (await sender.send(replace(heartbeat(), run_id="old-run"))).rejected == 1
    assert reasons(network)[-1] == DropReason.WRONG_RUN
    assert (await sender.send(heartbeat(timestamp=1))).rejected == 1
    assert reasons(network)[-1] == DropReason.FUTURE_TIMESTAMP
    with pytest.raises(ValueError):
        await sender.send({})


@pytest.mark.asyncio
async def test_async_receive_delivery_close_and_reconnect_do_not_spin(fleet):
    sender = fleet.nodes["r1"].endpoint
    receiver = fleet.nodes["r2"].endpoint
    waiting = asyncio.create_task(receiver.receive())
    await asyncio.sleep(0)  # Test-only scheduler yield, not simulated latency.
    assert not waiting.done()
    await sender.send(heartbeat())
    fleet.network.pump()
    assert await waiting == heartbeat()
    fleet.network.disconnect_robot("r2")
    with pytest.raises(EndpointOffline):
        await receiver.receive()
    fleet.network.reconnect_robot("r2")
    waiting = asyncio.create_task(receiver.receive())
    await asyncio.sleep(0)
    assert not waiting.done()
    await fleet.network.close()
    with pytest.raises(EndpointClosed):
        await waiting
    assert receiver.pending == fleet.network.pending == 0
    assert (await sender.send(heartbeat())).rejected == 1


@pytest.mark.asyncio
async def test_waiting_receivers_wake_on_disconnect(fleet):
    receiver = fleet.nodes["r2"].endpoint
    waits = [asyncio.create_task(receiver.receive()) for _ in range(2)]
    await asyncio.sleep(0)
    fleet.network.disconnect_robot("r2")
    for waiting in waits:
        with pytest.raises(EndpointOffline):
            await waiting


@pytest.mark.asyncio
async def test_event_drain_statistics_and_clock_reset_guard(fleet):
    await fleet.nodes["r1"].endpoint.send(heartbeat())
    fleet.clock.advance()
    fleet.network.pump()
    events = fleet.network.drain_events()
    assert events and not fleet.network.events
    assert fleet.network.statistics[EventKind.MESSAGE_DELIVERED] == 1
    await fleet.network.close()
    fleet.clock.reset()
    with pytest.raises(RuntimeError, match="reset"):
        fleet.network.pump()


@pytest.mark.asyncio
async def test_registration_fault_validation_and_empty_broadcast():
    clock = VirtualClock()
    clock.start()
    network = SimulatedNetwork(clock)
    endpoint = network.register("r1", (0, 0))
    assert (await endpoint.send(heartbeat(recipient=None))).rejected == 1
    with pytest.raises(ValueError):
        network.register("r1", (1, 0))
    with pytest.raises(ValueError):
        network.disconnect_robot("unknown")
    with pytest.raises(ValueError):
        network.block_link("r1", "r1")
    with pytest.raises(ValueError):
        network.set_packet_loss(-1)
    with pytest.raises(ValueError):
        network.set_latency(2, 1)
    await network.close()
    await network.close()
    with pytest.raises(ValueError):
        network.register("r2", (1, 0))
