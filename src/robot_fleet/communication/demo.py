"""Bounded headless coordination demonstration, not a physical simulation engine."""

import math
from dataclasses import asdict
from typing import Any

from robot_fleet.communication.faults import FaultConfig
from robot_fleet.communication.messages import Message, MessageType, StatusPayload
from robot_fleet.communication.network import SimulatedNetwork
from robot_fleet.models import Robot, Task
from robot_fleet.simulation.clock import VirtualClock
from robot_fleet.task_allocation.ownership import OwnershipConfig, OwnershipNode


async def network_demo(
    *, latency: float = 0, packet_loss: float = 0, seed: int = 0
) -> dict[str, Any]:
    """Announce/bid/own, disconnect owner, wait for expiry and recover by survivors.

    Explicitly report NO_QUORUM under excessive loss instead of fabricating a
    successful assignment. Demo orchestration supplies a fixed-cost policy only.
    """
    faults = FaultConfig(packet_loss, latency, latency, random_seed=seed)
    if latency > 10:
        raise ValueError("network-demo latency is capped at 10 seconds for bounded output")
    clock = VirtualClock()
    clock.start()
    timing = OwnershipConfig(
        accept_timeout=max(3, 4 * (latency + 0.1) + 1),
        lease_duration=max(15, 4 * (latency + 0.1) + 8),
    )
    timing.validate_latency_budget(latency, clock.tick_duration)
    network = SimulatedNetwork(clock, faults)
    members = ("r1", "r2", "r3")
    nodes = tuple(
        OwnershipNode(
            Robot(robot_id, (i, 0)),
            network.register(robot_id, (i, 0)),
            clock,
            members,
            config=timing,
        )
        for i, robot_id in enumerate(members)
    )
    phases: list[dict[str, Any]] = []

    async def flush() -> None:
        for _ in range(32):
            delivered = network.pump()
            processed = sum([await node.process_inbox() for node in nodes])
            if delivered + processed == 0:
                return
        raise RuntimeError("demo message cascade exceeded its phase bound")

    async def advance(seconds: float) -> None:
        for _ in range(math.ceil(seconds / clock.tick_duration)):
            for node in nodes:
                if node.endpoint.connected:
                    await node.tick()
            await flush()
            clock.advance()
        await flush()

    def snapshot(label: str) -> None:
        phases.append(
            {
                "phase": label,
                "time": clock.time,
                "ownership": {
                    n.robot.id: asdict(n.ownership["t1"]) for n in nodes if "t1" in n.ownership
                },
                "valid_owners": [n.robot.id for n in nodes if n.owns("t1")],
            }
        )

    async def assign(proposer: OwnershipNode, participants: tuple[OwnershipNode, ...]) -> None:
        announcement = await proposer.announce(Task("t1", (5, 5)))
        interval = max(1, 2 * latency + 0.2)
        for _ in range(5):
            await advance(interval)
            if all("t1" in n.tasks for n in participants):
                break
            await proposer.endpoint.send(announcement)
        bids: list[tuple[OwnershipNode, Message]] = []
        for node in participants:
            if "t1" in node.tasks:
                bids.append(
                    (node, await node.bid("t1", {"r1": 3, "r2": 1, "r3": 2}[node.robot.id]))
                )
        for _ in range(4):
            await advance(interval)
            if len(proposer.bids("t1")) == len(participants):
                break
            for node, message in bids:
                await node.endpoint.send(message)
        if not proposer.bids("t1"):
            return
        award = await proposer.award("t1")
        for _ in range(math.ceil(timing.accept_timeout / interval)):
            await advance(interval)
            if any(n.owns("t1") for n in participants):
                return
            await proposer.endpoint.send(award)

    try:
        for node in nodes:
            await node.endpoint.send(
                Message(
                    f"status:{node.robot.id}",
                    node.robot.id,
                    None,
                    MessageType.ROBOT_STATUS,
                    clock.time,
                    StatusPayload(node.robot.position, node.robot.state),
                )
            )
        await assign(nodes[0], nodes)
        snapshot("award_accept")
        owner = next((n for n in nodes if n.owns("t1")), None)
        if owner is None:
            outcome = "NO_QUORUM"
        else:
            certificate = owner.ownership["t1"].certificate
            assert certificate is not None
            network.disconnect_robot(owner.robot.id)
            snapshot("owner_disconnected")
            await advance(max(0, certificate.proposal.expires_at - clock.time) + 0.2)
            snapshot("lease_expired")
            survivors = tuple(n for n in nodes if n is not owner)
            await assign(survivors[0], survivors)
            snapshot("recovery")
            network.reconnect_robot(owner.robot.id)
            await (
                owner.synchronize()
            )  # Its retained, stale view cannot supersede a newer certificate.
            await advance(max(0.5, 2 * latency + 0.2))
            snapshot("reconnect_sync")
            outcome = "RECOVERED" if any(n.owns("t1") for n in survivors) else "RECOVERY_NO_QUORUM"
        events = sorted(
            network.events + tuple(event for n in nodes for event in n.events),
            key=lambda event: (
                event.timestamp,
                str(dict(event.details)["component"]),
                event.sequence,
            ),
        )
        return {
            "outcome": outcome,
            "config": asdict(faults),
            "timing": asdict(timing),
            "phases": phases,
            "events": [asdict(event) for event in events],
        }
    finally:
        await network.close()
