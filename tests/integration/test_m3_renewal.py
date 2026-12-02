from dataclasses import replace

import pytest

from robot_fleet.communication import Message, MessageType
from robot_fleet.communication.messages import AcceptPayload, AnnouncementPayload, GrantPayload
from robot_fleet.models import EventKind, TaskState
from robot_fleet.task_allocation.records import LeaseCertificate, LeaseProposal


@pytest.mark.asyncio
async def test_renewal_preserves_owner_progress_and_extends_majority_reservations(fleet):
    await fleet.establish()
    owner = fleet.nodes["r2"]
    await owner.start("t1")
    await fleet.flush()
    old = owner.ownership["t1"].certificate
    await fleet.advance(100)
    request = await owner.renew("t1")
    await fleet.flush()
    new = owner.ownership["t1"].certificate
    assert new.proposal.owner_id == old.proposal.owner_id == "r2"
    assert new.proposal.epoch >= old.proposal.epoch + 2
    assert new.proposal.expires_at == 25
    assert len(new.voters) >= owner.quorum
    assert all(n.ownership["t1"].status == TaskState.IN_PROGRESS for n in fleet.nodes.values())
    assert all(n.reservations["t1"] == new.proposal for n in fleet.nodes.values())
    assert request.payload.previous == old
    await fleet.advance(60)
    assert owner.owns("t1")  # Original lease expired, continuation did not.
    fleet.assert_safe()


@pytest.mark.asyncio
async def test_duplicate_renewal_and_fresh_id_replay_do_not_extend_deadlines(fleet):
    await fleet.establish()
    await fleet.advance(100)
    owner = fleet.nodes["r2"]
    request = await owner.renew("t1")
    await fleet.flush()
    before = owner.ownership["t1"]
    for index in range(3):
        await owner.endpoint.send(replace(request, message_id=f"repeat-renew-{index}"))
    await fleet.flush()
    assert owner.ownership["t1"] == before
    assert sum(e.kind == EventKind.LEASE_RENEWED for e in owner.events) == 1


@pytest.mark.asyncio
async def test_minority_owner_cannot_renew_and_stops_at_original_expiry(fleet):
    await fleet.establish()
    await fleet.advance(100)
    owner = fleet.nodes["r2"]
    fleet.network.block_link("r2", "r1")
    fleet.network.block_link("r2", "r3")
    await owner.renew("t1")
    await fleet.advance(50)
    assert not owner.owns("t1")
    assert not owner.renewal_pending("t1")
    await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert fleet.nodes["r3"].owns("t1")
    assert not owner.owns("t1")
    fleet.assert_safe()


@pytest.mark.asyncio
async def test_partial_renewal_grants_cannot_be_freed_by_expired_old_certificate(fleet):
    await fleet.establish()
    await fleet.advance(100)
    owner = fleet.nodes["r2"]
    fleet.network.set_packet_loss(1)
    request = await owner.renew("t1")
    await fleet.nodes["r1"].handle(request)  # Majority voted, return grant lost.
    await fleet.advance(60)
    assert not owner.owns("t1")
    assert fleet.nodes["r1"].reservations["t1"].expires_at == 25
    fleet.network.set_packet_loss(0)
    await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert not fleet.nodes["r3"].owns("t1")
    await fleet.advance(91)
    await fleet.nodes["r1"].award("t1", "r1")
    await fleet.flush()
    assert fleet.nodes["r1"].owns("t1")
    fleet.assert_safe()


@pytest.mark.asyncio
async def test_renewal_and_competing_normal_award_never_overlap(fleet):
    await fleet.establish()
    await fleet.advance(100)
    await fleet.nodes["r2"].renew("t1")
    await fleet.nodes["r3"].award("t1", "r1")
    await fleet.flush()
    fleet.assert_safe()
    assert fleet.nodes["r2"].owns("t1")
    assert not fleet.nodes["r1"].owns("t1")


@pytest.mark.asyncio
async def test_finish_can_fence_an_unconfirmed_same_owner_extension(fleet):
    await fleet.establish()
    await fleet.advance(100)
    owner = fleet.nodes["r2"]
    await owner.start("t1")
    await owner.renew("t1")
    # Finish before remote renewal replies: terminal intent fences pending extension.
    await owner.finish("t1")
    await fleet.flush()
    assert owner.ownership["t1"].status == TaskState.COMPLETED
    assert not owner.owns("t1")
    assert not owner.renewal_pending("t1")
    await fleet.advance(300)
    assert all(n.ownership["t1"].status == TaskState.COMPLETED for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_release_retains_latest_renewal_reservation(fleet):
    await fleet.establish()
    await fleet.advance(100)
    owner = fleet.nodes["r2"]
    await owner.renew("t1")
    await fleet.flush()
    await owner.release("t1")
    await fleet.flush()
    await fleet.advance(60)
    await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert not fleet.nodes["r3"].owns("t1")
    assert fleet.nodes["r1"].reservations["t1"].expires_at == 25


@pytest.mark.asyncio
async def test_abandonment_guard_requires_fresh_assignment_after_reconnect(fleet):
    await fleet.establish()
    owner = fleet.nodes["r2"]
    owner.suspend_execution()
    fleet.network.disconnect_robot("r2")
    fleet.network.reconnect_robot("r2")
    assert owner.valid_owner("t1") == "r2"
    assert not owner.owns("t1")
    with pytest.raises(ValueError):
        await owner.renew("t1")
    await fleet.advance(151)
    await fleet.nodes["r1"].award("t1", "r2")
    await fleet.flush()
    assert owner.owns("t1")


@pytest.mark.asyncio
async def test_late_old_grants_do_not_resurrect_an_expired_renewal(fleet):
    await fleet.establish()
    await fleet.advance(100)
    owner = fleet.nodes["r2"]
    fleet.network.set_packet_loss(1)
    request = await owner.renew("t1")
    await fleet.advance(51)
    for robot_id in ("r1", "r3"):
        await owner.handle(
            Message(
                f"late-{robot_id}",
                robot_id,
                "r2",
                MessageType.OWNERSHIP_GRANT,
                fleet.clock.time,
                GrantPayload(request.payload.proposal, robot_id),
                correlation_id="renew",
            )
        )
    assert not owner.owns("t1")
    assert owner.ownership["t1"].status == TaskState.WAITING


@pytest.mark.asyncio
@pytest.mark.parametrize("rounds", [1, 3, 6])
async def test_repeated_renewals_then_terminal_fencing(fleet, rounds):
    await fleet.establish()
    owner = fleet.nodes["r2"]
    for _ in range(rounds):
        await fleet.advance(100)
        await owner.renew("t1")
        await fleet.flush()
        assert owner.owns("t1")
        fleet.assert_safe()
    await owner.finish("t1")
    await fleet.flush()
    assert all(n.ownership["t1"].status == TaskState.COMPLETED for n in fleet.nodes.values())


@pytest.mark.parametrize(
    "fields",
    [
        {"owner_id": "r3"},
        {"proposer_id": "r1"},
        {"task_id": "other"},
        {"epoch": 2},
        {"issued_at": 15, "accept_by": 18, "expires_at": 30},
        {"expires_at": 14},
    ],
)
def test_invalid_renewal_shape_rejected(fields):
    old = LeaseCertificate(LeaseProposal("t1", 1, "r1", "r2", 0, 3, 15), ("r1", "r2"))
    new = replace(LeaseProposal("t1", 3, "r2", "r2", 10, 13, 25), **fields)
    with pytest.raises(ValueError):
        AcceptPayload(new, previous=old)


def test_new_optional_wire_fields_and_legacy_decode():
    old = LeaseCertificate(LeaseProposal("t1", 1, "r1", "r2", 0, 3, 15), ("r1", "r2"))
    proposal = LeaseProposal("t1", 3, "r2", "r2", 10, 13, 25)
    message = Message(
        "renew",
        "r2",
        None,
        MessageType.TASK_ACCEPT,
        10,
        AcceptPayload(proposal, previous=old),
        correlation_id="prior",
    )
    assert Message.from_json(message.to_json()) == message
    legacy = replace(message, payload=AcceptPayload(old.proposal), created_at=0).to_dict()
    del legacy["payload"]["previous"]
    assert Message.from_dict(legacy).payload.previous is None
    from robot_fleet.models import Task

    announcement = Message(
        "announce",
        "r1",
        None,
        MessageType.TASK_ANNOUNCEMENT,
        0,
        AnnouncementPayload(Task("t", (1, 1)), 1),
    ).to_dict()
    del announcement["payload"]["bid_deadline"]
    assert Message.from_dict(announcement).payload.bid_deadline is None
