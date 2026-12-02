from dataclasses import FrozenInstanceError, replace

import pytest

from robot_fleet.communication.channel import SendReceipt
from robot_fleet.communication.faults import FaultConfig
from robot_fleet.communication.liveness import HeartbeatConfig
from robot_fleet.communication.messages import (
    AcceptPayload,
    AnnouncementPayload,
    AwardPayload,
    BidPayload,
    GrantPayload,
    Message,
    MessageType,
    ProtocolReason,
    RejectPayload,
    ReleasePayload,
    StatusPayload,
    SyncPayload,
    TerminalPayload,
    TerminalVotePayload,
)
from robot_fleet.models import CommunicationConfig, RobotState, Task, TaskState
from robot_fleet.task_allocation.ownership import OwnershipConfig
from robot_fleet.task_allocation.records import (
    LeaseCertificate,
    LeaseProposal,
    OwnershipRecord,
    TerminalIntent,
)


def sample_message(kind):
    proposal = LeaseProposal("t1", 1, "r1", "r2", 0, 3, 15)
    certificate = LeaseCertificate(proposal, ("r1", "r2"))
    intent = TerminalIntent(certificate, TaskState.COMPLETED, 0)
    released = OwnershipRecord("t1", 2, certificate=certificate, released_by="r2")
    payloads = {
        MessageType.HEARTBEAT: StatusPayload((0, 0), RobotState.IDLE),
        MessageType.ROBOT_STATUS: StatusPayload((1, 0), RobotState.MOVING),
        MessageType.TASK_ANNOUNCEMENT: AnnouncementPayload(Task("t1", (5, 5)), 1),
        MessageType.TASK_BID: BidPayload("t1", 1, 2),
        MessageType.TASK_AWARD: AwardPayload(proposal),
        MessageType.TASK_ACCEPT: AcceptPayload(proposal, certificate),
        MessageType.OWNERSHIP_GRANT: GrantPayload(proposal, "r1"),
        MessageType.TASK_REJECT: RejectPayload("t1", 1, ProtocolReason.CONFLICT),
        MessageType.TASK_RELEASE: ReleasePayload(released),
        MessageType.TASK_COMPLETE: TerminalPayload(intent),
        MessageType.TASK_CANCEL: TerminalPayload(replace(intent, status=TaskState.FAILED)),
        MessageType.TERMINAL_VOTE: TerminalVotePayload(intent, "r1"),
        MessageType.OWNERSHIP_SYNC: SyncPayload((OwnershipRecord("t1"),), (Task("t1", (5, 5)),)),
    }
    return Message("m1", "r1", "r2", kind, 0, payloads[kind], correlation_id="m0")


@pytest.mark.parametrize("kind", list(MessageType))
def test_all_message_types_strict_round_trip(kind):
    message = sample_message(kind)
    assert Message.from_json(message.to_json()) == message
    assert Message.from_dict(message.to_dict()) == message
    assert Message.from_json(message.to_json()).to_json() == message.to_json()
    with pytest.raises(FrozenInstanceError):
        message.sender_id = "r3"


@pytest.mark.parametrize(
    "fields",
    [
        {"message_id": ""},
        {"sender_id": " r1"},
        {"recipient_id": ""},
        {"message_type": "HEARTBEAT"},
        {"payload": {}},
        {"created_at": float("nan")},
        {"created_at": -1},
        {"created_at": True},
        {"correlation_id": ""},
        {"run_id": ""},
        {"protocol_version": 2},
        {"membership_version": True},
        {"protocol_version": 0},
        {"payload": BidPayload("t1", 1, 0)},
    ],
)
def test_invalid_envelope(fields):
    with pytest.raises(ValueError):
        replace(sample_message(MessageType.HEARTBEAT), **fields)


@pytest.mark.parametrize(
    "kind",
    [
        MessageType.TASK_BID,
        MessageType.TASK_ACCEPT,
        MessageType.TASK_REJECT,
        MessageType.OWNERSHIP_GRANT,
        MessageType.TERMINAL_VOTE,
    ],
)
def test_replies_require_correlation(kind):
    with pytest.raises(ValueError, match="correlation"):
        replace(sample_message(kind), correlation_id=None)


@pytest.mark.parametrize(
    "factory,args",
    [
        (StatusPayload, ([0, 0], RobotState.IDLE)),
        (StatusPayload, ((0, 0), "IDLE")),
        (AnnouncementPayload, ({}, 1)),
        (AnnouncementPayload, (Task("t", (0, 0)), True)),
        (BidPayload, ("t", 1, -1)),
        (BidPayload, ("", 1, 0)),
        (AwardPayload, ({},)),
        (AcceptPayload, ({},)),
        (GrantPayload, ({}, "r")),
        (RejectPayload, ("t", 1, "STALE")),
        (ReleasePayload, (OwnershipRecord("t"),)),
        (TerminalPayload, ({},)),
        (TerminalVotePayload, ({}, "r")),
        (SyncPayload, ([],)),
        (SyncPayload, ((OwnershipRecord("t"), OwnershipRecord("t")),)),
    ],
)
def test_invalid_payloads(factory, args):
    with pytest.raises(ValueError):
        factory(*args)


def test_terminal_type_must_match_status():
    with pytest.raises(ValueError, match="status"):
        replace(sample_message(MessageType.TASK_COMPLETE), message_type=MessageType.TASK_CANCEL)


@pytest.mark.parametrize(
    "text",
    [
        '{"$type":"Message", "$type":"Message"}',
        '{"$enum":"NotAType", "value":"IDLE"}',
        '{"$type":"os.system"}',
        '{"$tuple":{},"extra":1}',
        "NaN",
        "Infinity",
        "[1,2]",
        '{"$enum":"RobotState", "value":"UNKNOWN"}',
        "null",
    ],
)
def test_invalid_wire_json(text):
    with pytest.raises(ValueError):
        Message.from_json(text)


def test_wire_unknown_missing_and_mutable_fields_rejected():
    message = sample_message(MessageType.HEARTBEAT)
    value = message.to_dict()
    value["typo"] = 1
    with pytest.raises(ValueError):
        Message.from_dict(value)
    value = message.to_dict()
    del value["sender_id"]
    with pytest.raises(ValueError):
        Message.from_dict(value)
    value = message.to_dict()
    value["payload"]["position"] = [0, 0]
    with pytest.raises(ValueError):
        Message.from_dict(value)


@pytest.mark.parametrize(
    "fields",
    [
        {"epoch": 0},
        {"epoch": True},
        {"owner_id": ""},
        {"issued_at": -1},
        {"accept_by": 0},
        {"expires_at": 2},
        {"expires_at": float("inf")},
    ],
)
def test_invalid_proposal(fields):
    with pytest.raises(ValueError):
        LeaseProposal(
            **(
                {
                    "task_id": "t",
                    "epoch": 1,
                    "proposer_id": "r1",
                    "owner_id": "r2",
                    "issued_at": 0,
                    "accept_by": 3,
                    "expires_at": 15,
                }
                | fields
            )
        )


def test_certificate_and_record_validation():
    proposal = LeaseProposal("t", 1, "r1", "r2", 0, 3, 15)
    for voters in (["r1", "r2"], ("r2", "r1"), ("r2", "r2"), ("r1",)):
        with pytest.raises(ValueError):
            LeaseCertificate(proposal, voters)
    cert = LeaseCertificate(proposal, ("r1", "r2"))
    with pytest.raises(ValueError):
        AcceptPayload(proposal, LeaseCertificate(replace(proposal, epoch=2), cert.voters))
    for fields in (
        {"epoch": 1},
        {"status": "WAITING"},
        {"owner_id": "r1"},
        {"epoch": 2, "certificate": cert},  # Premature unilateral expiry.
        {"epoch": 2, "certificate": cert, "released_by": "r3"},
        {"epoch": 1, "status": TaskState.ASSIGNED, "certificate": cert, "owner_id": "r1"},
    ):
        with pytest.raises(ValueError):
            OwnershipRecord("t", **fields)
    with pytest.raises(ValueError):
        TerminalIntent(cert, TaskState.WAITING, 1)
    with pytest.raises(ValueError):
        TerminalIntent(cert, TaskState.COMPLETED, 15)


@pytest.mark.parametrize(
    "factory,fields",
    [
        (FaultConfig, {"packet_loss_probability": 1.1}),
        (FaultConfig, {"min_latency": -1}),
        (FaultConfig, {"min_latency": 1, "max_latency": 0}),
        (FaultConfig, {"communication_range": -1}),
        (FaultConfig, {"random_seed": True}),
        (FaultConfig, {"mailbox_capacity": 0}),
        (FaultConfig, {"pending_capacity": 0}),
        (FaultConfig, {"max_latency": float("nan")}),
        (HeartbeatConfig, {"interval": 0}),
        (HeartbeatConfig, {"suspected_after": 1}),
        (HeartbeatConfig, {"offline_after": 2}),
        (HeartbeatConfig, {"offline_after": float("inf")}),
        (OwnershipConfig, {"accept_timeout": 1}),
        (OwnershipConfig, {"lease_duration": 3}),
        (OwnershipConfig, {"deduplication_capacity": 0}),
        (OwnershipConfig, {"heartbeat": {}}),
    ],
)
def test_invalid_m2_configuration(factory, fields):
    with pytest.raises(ValueError):
        factory(**fields)


def test_m1_communication_adapter_and_latency_budget():
    old = CommunicationConfig(
        latency=0.5, jitter=0.1, packet_loss=0.2, radius=10, mailbox_capacity=32
    )
    new = FaultConfig.from_communication(old, seed=5)
    assert new.min_latency == 0.4 and new.max_latency == 0.6
    assert new.packet_loss_probability == 0.2 and new.communication_range == 10
    assert new.random_seed == 5 and new.mailbox_capacity == 32
    OwnershipConfig().validate_latency_budget(0.5, 0.1)
    with pytest.raises(ValueError, match="budget"):
        OwnershipConfig().validate_latency_budget(1, 0.1)
    with pytest.raises(ValueError):
        SendReceipt("m", queued=-1)
