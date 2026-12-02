from dataclasses import replace
from random import Random

import pytest

from robot_fleet.communication import FaultConfig, Message, MessageType
from robot_fleet.communication.messages import (
    AwardPayload,
    BidPayload,
    SyncPayload,
)
from robot_fleet.models import EventKind, Task, TaskState
from robot_fleet.task_allocation.records import LeaseCertificate, LeaseProposal, OwnershipRecord
from tests.support import CoordinationHarness


def changes(node):
    return [e for e in node.events if e.kind == EventKind.OWNERSHIP_CHANGED]


@pytest.mark.asyncio
async def test_successful_award_accept_is_quorum_confirmed(fleet):
    award = await fleet.establish()
    owner = fleet.nodes["r2"]
    record = owner.ownership["t1"]
    assert record.status == TaskState.ASSIGNED
    assert record.owner_id == "r2"
    assert record.epoch == award.payload.proposal.epoch == 1
    assert len(record.certificate.voters) >= owner.quorum
    assert "r2" in record.certificate.voters
    assert all(n.valid_owner("t1") == "r2" for n in fleet.nodes.values())
    assert len(changes(owner)) == 1
    await owner.start("t1")
    await fleet.flush()
    assert all(n.ownership["t1"].status == TaskState.IN_PROGRESS for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_duplicate_award_and_different_id_replay_are_idempotent(fleet):
    award = await fleet.establish()
    before = {r: len(changes(n)) for r, n in fleet.nodes.items()}
    for _ in range(3):
        await fleet.nodes["r1"].endpoint.send(award)
    await fleet.nodes["r1"].endpoint.send(replace(award, message_id="another-award-id"))
    await fleet.flush()
    assert {r: len(changes(n)) for r, n in fleet.nodes.items()} == before
    assert fleet.nodes["r2"].owns("t1")


@pytest.mark.asyncio
async def test_owner_release_invalidates_old_awards_without_freeing_voter_reservations(fleet):
    old_award = await fleet.establish()
    owner = fleet.nodes["r2"]
    await owner.release("t1")
    await fleet.flush()
    assert all(n.ownership["t1"].status == TaskState.WAITING for n in fleet.nodes.values())
    assert all(n.ownership["t1"].epoch == 2 for n in fleet.nodes.values())
    assert all(not n.owns("t1") for n in fleet.nodes.values())
    await fleet.nodes["r1"].endpoint.send(replace(old_award, message_id="stale-award"))
    await fleet.flush()
    assert not owner.owns("t1")
    await fleet.nodes["r1"].announce(Task("t1", (5, 5)))
    await fleet.flush()
    await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert not fleet.nodes["r3"].owns("t1")  # Even release does not allow overlapping grants.
    assert all(n.reservations["t1"].epoch == 1 for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_newer_epoch_after_expiry_wins_and_stale_release_is_ignored(fleet):
    old_award = await fleet.establish()
    release = await fleet.nodes["r2"].release("t1")
    await fleet.flush()
    await fleet.advance(150)
    await fleet.nodes["r1"].announce(Task("t1", (5, 5)))
    await fleet.flush()
    new_award = await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert new_award.payload.proposal.epoch == 3
    assert fleet.nodes["r3"].owns("t1")
    await fleet.nodes["r2"].endpoint.send(replace(release, message_id="late-release"))
    await fleet.nodes["r1"].endpoint.send(replace(old_award, message_id="late-award"))
    await fleet.flush()
    assert all(n.ownership["t1"].epoch == 3 for n in fleet.nodes.values())
    assert all(n.valid_owner("t1") == "r3" for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_awarded_candidate_offline_before_acceptance(fleet):
    await fleet.discover()
    fleet.network.set_latency(0.5, 0.5)
    await fleet.nodes["r1"].award("t1", "r2")
    fleet.network.disconnect_robot("r2")
    await fleet.advance(160)
    assert all(n.valid_owner("t1") is None for n in fleet.nodes.values())
    assert fleet.nodes["r1"].ownership["t1"].status == TaskState.WAITING
    fleet.network.reconnect_robot("r2")
    await fleet.advance(10)
    assert not fleet.nodes["r2"].owns("t1")


@pytest.mark.asyncio
async def test_disconnect_after_award_before_grants_does_not_create_ownership(fleet):
    await fleet.discover()
    await fleet.nodes["r1"].award("t1", "r2")
    fleet.network.pump()
    fleet.network.set_latency(0.5, 0.5)
    await fleet.nodes["r2"].process_inbox()
    fleet.network.disconnect_robot("r2")
    await fleet.advance(40)
    assert all(n.valid_owner("t1") is None for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_lost_grants_retry_with_new_message_ids(fleet):
    await fleet.discover()
    fleet.network.set_packet_loss(1)
    award = Message(
        "manual-award",
        "r1",
        "r2",
        MessageType.TASK_AWARD,
        0,
        AwardPayload(LeaseProposal("t1", 1, "r1", "r2", 0, 3, 15)),
    )
    await fleet.nodes["r2"].handle(award)
    assert not fleet.nodes["r2"].owns("t1")
    fleet.network.set_packet_loss(0)
    await fleet.advance(1)
    assert fleet.nodes["r2"].owns("t1")


@pytest.mark.asyncio
async def test_bids_and_ties_are_deterministic_on_each_replica(fleet):
    await fleet.discover()
    for robot_id in ("r3", "r2", "r1"):
        await fleet.nodes[robot_id].bid("t1", 5)
    await fleet.flush()
    expected = ((5, "r1"), (5, "r2"), (5, "r3"))
    assert all(n.bids("t1") == expected for n in fleet.nodes.values())
    award = await fleet.nodes["r3"].award("t1")
    await fleet.flush()
    assert award.payload.proposal.owner_id == "r1"
    assert fleet.nodes["r1"].owns("t1")


@pytest.mark.asyncio
async def test_duplicate_and_reordered_bid_revisions_use_minimum_cost(fleet):
    await fleet.discover()
    for cost in (8, 3, 8, 5):
        await fleet.nodes["r2"].bid("t1", cost)
    await fleet.flush()
    assert all(n.bids("t1") == ((3, "r2"),) for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_concurrent_proposers_do_not_create_two_owners(fleet):
    await fleet.discover()
    await fleet.nodes["r1"].award("t1", "r2")
    await fleet.nodes["r3"].award("t1", "r1")
    await fleet.flush()
    fleet.assert_safe()
    assert sum(n.owns("t1") for n in fleet.nodes.values()) <= 1
    await fleet.advance(40)
    fleet.assert_safe()


@pytest.mark.asyncio
async def test_one_robot_cannot_accept_simultaneous_tasks(fleet):
    await fleet.discover()
    await fleet.discover(Task("t2", (6, 5)))
    await fleet.nodes["r1"].award("t1", "r2")
    await fleet.nodes["r3"].award("t2", "r2")
    await fleet.flush()
    assert sum(fleet.nodes["r2"].owns(t) for t in ("t1", "t2")) == 1


@pytest.mark.asyncio
async def test_owner_disconnect_expiry_recovery_and_stale_reconnect_sync(fleet):
    await fleet.establish()
    owner = fleet.nodes["r2"]
    stale = owner.ownership["t1"]
    fleet.network.disconnect_robot("r2")
    await fleet.advance(149)
    assert not owner.owns("t1")
    assert fleet.nodes["r1"].valid_owner("t1") == "r2"
    await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert not fleet.nodes["r3"].owns("t1")
    await fleet.advance(2)
    await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert fleet.nodes["r3"].owns("t1")
    fleet.network.reconnect_robot("r2")
    message = Message(
        "stale-sync",
        "r2",
        None,
        MessageType.OWNERSHIP_SYNC,
        fleet.clock.time,
        SyncPayload((stale,), (Task("t1", (5, 5)),)),
    )
    await owner.endpoint.send(message)
    await fleet.nodes["r3"].synchronize()
    await fleet.flush()
    assert all(n.valid_owner("t1") == "r3" for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_minority_partition_stops_and_does_not_override_live_lease(fleet):
    await fleet.establish()
    fleet.network.block_link("r1", "r2")
    fleet.network.block_link("r2", "r3")
    await fleet.advance(70)
    assert fleet.nodes["r2"].owns("t1")  # Local connection alive; original lease not expired.
    assert all(p.liveness.value == "OFFLINE" for p in fleet.nodes["r2"].peers.views)
    await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert not fleet.nodes["r3"].owns("t1")
    await fleet.advance(81)
    assert not fleet.nodes["r2"].owns("t1")
    await fleet.nodes["r1"].award("t1", "r3")
    await fleet.flush()
    assert fleet.nodes["r3"].owns("t1")
    fleet.network.restore_link("r1", "r2")
    fleet.network.restore_link("r2", "r3")
    await fleet.advance(20)
    assert fleet.nodes["r2"].valid_owner("t1") == "r3"


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.asyncio
async def test_certified_terminal_tasks_cannot_be_reclaimed(fleet, cancel):
    await fleet.establish()
    await fleet.nodes["r2"].start("t1")
    await fleet.flush()
    terminal = await fleet.nodes["r2"].finish("t1", cancel=cancel)
    assert not fleet.nodes["r2"].owns("t1")
    await fleet.flush()
    status = TaskState.FAILED if cancel else TaskState.COMPLETED
    assert all(n.ownership["t1"].status == status for n in fleet.nodes.values())
    await fleet.advance(200)
    for node in fleet.nodes.values():
        with pytest.raises(ValueError, match="terminal"):
            await node.announce(Task("t1", (5, 5)))
    await fleet.nodes["r2"].endpoint.send(terminal)
    await fleet.flush()
    assert all(n.ownership["t1"].status == status for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_terminal_quorum_blocks_reassignment_even_if_commit_sync_is_lost(fleet):
    await fleet.establish()
    fleet.network.disconnect_robot("r3")
    await fleet.nodes["r2"].finish("t1")
    await fleet.flush()
    assert fleet.nodes["r1"].ownership["t1"].status == TaskState.COMPLETED
    await fleet.advance(151)
    fleet.network.reconnect_robot("r3")
    # Process no sync yet: its old view is stale, but other voters retain terminal fences.
    await fleet.nodes["r3"].award("t1", "r3")
    await fleet.flush()
    assert not fleet.nodes["r3"].owns("t1")
    await fleet.nodes["r1"].synchronize()
    await fleet.flush()
    assert fleet.nodes["r3"].ownership["t1"].status == TaskState.COMPLETED


@pytest.mark.asyncio
async def test_terminal_votes_may_arrive_after_lease_expiry_but_cannot_race_new_ownership(fleet):
    await fleet.establish()
    await fleet.advance(149, maintain=False)
    await fleet.nodes["r2"].finish("t1")
    fleet.network.set_latency(1, 1)  # Requests already queued at zero; replies are delayed.
    await fleet.flush()
    assert not fleet.nodes["r2"].owns("t1")
    await fleet.advance(10)
    assert fleet.nodes["r2"].ownership["t1"].status == TaskState.COMPLETED
    assert fleet.nodes["r2"].ownership["t1"].updated_at == 14.9
    await fleet.advance(20)
    assert all(n.ownership["t1"].status == TaskState.COMPLETED for n in fleet.nodes.values())


@pytest.mark.asyncio
async def test_lost_terminal_requests_never_claim_completion_without_quorum(fleet):
    await fleet.establish()
    fleet.network.set_packet_loss(1)
    await fleet.nodes["r2"].finish("t1")
    assert fleet.nodes["r2"].ownership["t1"].status != TaskState.COMPLETED
    assert not fleet.nodes["r2"].owns("t1")
    fleet.network.set_packet_loss(0)
    await fleet.advance(1)
    assert fleet.nodes["r2"].ownership["t1"].status == TaskState.COMPLETED


@pytest.mark.asyncio
async def test_newer_uncertified_sync_and_wrong_run_cannot_override(fleet):
    await fleet.establish()
    node = fleet.nodes["r1"]
    current = node.ownership["t1"]
    proposal = LeaseProposal("t1", 99, "r3", "r3", 0, 3, 15)
    weak = OwnershipRecord("t1", 99, TaskState.ASSIGNED, "r3", LeaseCertificate(proposal, ("r3",)))
    message = Message("weak-sync", "r3", "r1", MessageType.OWNERSHIP_SYNC, 0, SyncPayload((weak,)))
    await node.handle(message)
    assert node.ownership["t1"] == current
    await node.handle(replace(message, message_id="wrong-run", run_id="old-run"))
    assert node.ownership["t1"] == current
    await node.handle(replace(message, message_id="outsider", sender_id="outsider"))
    assert node.ownership["t1"] == current


@pytest.mark.asyncio
async def test_pause_does_not_process_protocol_mailboxes_or_timeouts(fleet):
    await fleet.nodes["r1"].announce(Task("t1", (5, 5)))
    fleet.network.pump()
    fleet.clock.pause()
    assert await fleet.nodes["r2"].process_inbox() == 0
    await fleet.nodes["r2"].tick()
    assert "t1" not in fleet.nodes["r2"].tasks
    fleet.clock.start()
    await fleet.flush()
    assert "t1" in fleet.nodes["r2"].tasks


@pytest.mark.asyncio
async def test_same_message_id_with_different_payload_is_not_a_revision(fleet):
    await fleet.discover()
    message = await fleet.nodes["r2"].bid("t1", 5)
    await fleet.flush()
    await fleet.nodes["r2"].endpoint.send(replace(message, payload=BidPayload("t1", 1, 1)))
    await fleet.flush()
    assert fleet.nodes["r1"].bids("t1") == ((5, "r2"),)


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.asyncio
async def test_ownership_invariants_under_seeded_fault_schedules(seed):
    fleet = CoordinationHarness(FaultConfig(0.25, 0, 0.4, random_seed=seed))
    rng = Random(seed)
    try:
        announcement = await fleet.nodes["r1"].announce(Task("t1", (5, 5)))
        await fleet.advance(20)
        for step in range(180):
            if step % 15 == 0:
                for node in fleet.nodes.values():
                    if (
                        "t1" in node.tasks
                        and node.endpoint.connected
                        and node.valid_owner("t1") is None
                    ):
                        await node.award("t1", rng.choice(tuple(fleet.nodes)))
            if step == 30:
                fleet.network.block_link("r1", "r2")
            if step == 60:
                fleet.network.disconnect_robot("r3")
            if step == 90:
                fleet.network.restore_link("r1", "r2")
                fleet.network.reconnect_robot("r3")
            if step % 20 == 0:
                await fleet.nodes["r1"].endpoint.send(announcement)
            await fleet.advance()
            fleet.assert_safe()
        assert all(n.ownership["t1"].epoch >= 0 for n in fleet.nodes.values())
    finally:
        await fleet.network.close()


@pytest.mark.parametrize("members", [("r1",), ("r1", "r2", "r3", "r4", "r5")])
@pytest.mark.asyncio
async def test_quorum_sizes_and_no_permanent_announcer_dependency(members):
    fleet = CoordinationHarness(members=members)
    try:
        await fleet.discover()
        candidate = members[-1]
        if len(members) > 1:
            fleet.network.disconnect_robot("r1")
        proposer = fleet.nodes[candidate]
        await proposer.award("t1", candidate)
        await fleet.flush()
        assert proposer.owns("t1")
        assert proposer.quorum == len(members) // 2 + 1
    finally:
        await fleet.network.close()
