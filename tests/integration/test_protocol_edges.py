from dataclasses import replace

import pytest

from robot_fleet.communication.messages import (
    AcceptPayload,
    AwardPayload,
    GrantPayload,
    Message,
    MessageType,
    ReleasePayload,
    StatusPayload,
    SyncPayload,
)
from robot_fleet.models import AuctionConfig, EventKind, RobotState, Task, TaskState
from robot_fleet.task_allocation.ownership import OwnershipConfig
from robot_fleet.task_allocation.records import LeaseProposal, OwnershipRecord


@pytest.mark.asyncio
async def test_late_grants_cannot_finish_an_expired_acceptance(fleet):
    await fleet.discover()
    fleet.network.set_packet_loss(1)
    proposal = LeaseProposal("t1", 1, "r1", "r2", 0, 3, 15)
    await fleet.nodes["r2"].handle(
        Message(
            "offer",
            "r1",
            "r2",
            MessageType.TASK_AWARD,
            0,
            AwardPayload(proposal),
        )
    )
    fleet.clock.advance(30)
    for robot_id in ("r1", "r3"):
        await fleet.nodes["r2"].handle(
            Message(
                f"grant:{robot_id}",
                robot_id,
                "r2",
                MessageType.OWNERSHIP_GRANT,
                0,
                GrantPayload(proposal, robot_id),
                correlation_id="accept",
            )
        )
    assert not fleet.nodes["r2"].owns("t1")
    assert fleet.nodes["r2"].ownership["t1"].status == TaskState.WAITING


@pytest.mark.asyncio
async def test_newer_pending_award_supersedes_offer_but_not_its_voter_reservation(fleet):
    await fleet.discover()
    fleet.network.set_packet_loss(1)
    first = LeaseProposal("t1", 1, "r1", "r2", 0, 3, 15)
    newer = replace(first, epoch=2)
    node = fleet.nodes["r2"]
    for name, proposal in (("first", first), ("newer", newer)):
        await node.handle(
            Message(name, "r1", "r2", MessageType.TASK_AWARD, 0, AwardPayload(proposal))
        )
    assert node.reservations["t1"] == first
    for robot_id in ("r1", "r3"):
        await node.handle(
            Message(
                f"old-grant:{robot_id}",
                robot_id,
                "r2",
                MessageType.OWNERSHIP_GRANT,
                0,
                GrantPayload(first, robot_id),
                correlation_id="first-accept",
            )
        )
    assert not node.owns("t1")


@pytest.mark.asyncio
async def test_stale_certified_accept_after_release_cannot_restore_ownership(fleet):
    await fleet.establish()
    certificate = fleet.nodes["r2"].ownership["t1"].certificate
    await fleet.nodes["r2"].release("t1")
    await fleet.flush()
    message = Message(
        "old-accept",
        "r2",
        None,
        MessageType.TASK_ACCEPT,
        0,
        AcceptPayload(certificate.proposal, certificate),
        correlation_id="old-grant",
    )
    await fleet.nodes["r2"].endpoint.send(message)
    await fleet.flush()
    assert all(n.ownership["t1"].status == TaskState.WAITING for n in fleet.nodes.values())
    assert all(n.valid_owner("t1") is None for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_release_by_non_owner_and_wrong_grant_identity_are_rejected(fleet):
    await fleet.establish()
    current = fleet.nodes["r1"].ownership["t1"]
    forged_release = OwnershipRecord("t1", 2, certificate=current.certificate, released_by="r2")
    await fleet.nodes["r1"].handle(
        Message(
            "wrong-release",
            "r3",
            "r1",
            MessageType.TASK_RELEASE,
            0,
            ReleasePayload(forged_release),
        )
    )
    assert fleet.nodes["r1"].ownership["t1"] == current
    await fleet.nodes["r2"].handle(
        Message(
            "wrong-grant",
            "r1",
            "r2",
            MessageType.OWNERSHIP_GRANT,
            0,
            GrantPayload(current.certificate.proposal, "r3"),
            correlation_id="old-accept",
        )
    )
    assert fleet.nodes["r2"].owns("t1")


@pytest.mark.asyncio
async def test_sync_equal_epoch_cannot_regress_in_progress(fleet):
    await fleet.establish()
    assigned = fleet.nodes["r2"].ownership["t1"]
    await fleet.nodes["r2"].start("t1")
    await fleet.flush()
    await fleet.nodes["r3"].endpoint.send(
        Message(
            "old-phase",
            "r3",
            None,
            MessageType.OWNERSHIP_SYNC,
            0,
            SyncPayload((assigned,)),
        )
    )
    await fleet.flush()
    assert all(n.ownership["t1"].status == TaskState.IN_PROGRESS for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_peer_transitions_are_observable_and_not_shared(fleet):
    node = fleet.nodes["r1"]
    await node.handle(
        Message(
            "heartbeat",
            "r2",
            "r1",
            MessageType.HEARTBEAT,
            0,
            StatusPayload((1, 0), RobotState.IDLE),
        )
    )
    events = [e for e in node.events if e.kind == EventKind.PEER_STATE_CHANGED]
    assert dict(events[-1].details)["liveness"] == "ONLINE"
    assert fleet.nodes["r3"].peers.views[1].liveness.value == "SUSPECTED"
    fleet.clock.advance(60)
    await node.tick()
    events = [e for e in node.events if e.kind == EventKind.PEER_STATE_CHANGED]
    assert any(dict(e.details)["liveness"] == "OFFLINE" for e in events)


@pytest.mark.asyncio
async def test_invalid_commands_do_not_change_validated_state(fleet):
    node = fleet.nodes["r1"]
    with pytest.raises(ValueError):
        await node.announce(Task("future", (5, 5), created_at=1))
    assert not node.tasks
    with pytest.raises(ValueError):
        await node.bid("unknown", 0)
    await fleet.discover()
    with pytest.raises(ValueError):
        await node.award("t1")
    with pytest.raises(ValueError):
        await node.award("t1", "unknown")
    with pytest.raises(ValueError):
        await node.release("t1")
    with pytest.raises(ValueError):
        await node.start("t1")
    with pytest.raises(ValueError):
        await node.finish("t1")
    with pytest.raises(ValueError):
        await node.process_inbox(0)


def test_existing_auction_configuration_adapter():
    config = OwnershipConfig.from_auction(AuctionConfig(grant_timeout=4, lease_duration=20))
    assert config.accept_timeout == 4 and config.lease_duration == 20
    assert config.retry_interval == 1
