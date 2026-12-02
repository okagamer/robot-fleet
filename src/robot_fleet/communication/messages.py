"""Discriminated, immutable messages. No free-form mutable payload dictionaries."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from robot_fleet.models import CommunicationStatus, RobotState, Task, TaskState
from robot_fleet.models.validation import Cell, cell, identifier, integer, number
from robot_fleet.task_allocation.records import (
    LeaseCertificate,
    LeaseProposal,
    OwnershipRecord,
    TerminalIntent,
    identities,
)


class MessageType(StrEnum):
    HEARTBEAT = "HEARTBEAT"
    ROBOT_STATUS = "ROBOT_STATUS"
    TASK_ANNOUNCEMENT = "TASK_ANNOUNCEMENT"
    TASK_BID = "TASK_BID"
    TASK_AWARD = "TASK_AWARD"
    TASK_ACCEPT = "TASK_ACCEPT"
    TASK_REJECT = "TASK_REJECT"
    TASK_RELEASE = "TASK_RELEASE"
    TASK_COMPLETE = "TASK_COMPLETE"
    TASK_CANCEL = "TASK_CANCEL"
    OWNERSHIP_SYNC = "OWNERSHIP_SYNC"
    OWNERSHIP_GRANT = "OWNERSHIP_GRANT"
    TERMINAL_VOTE = "TERMINAL_VOTE"


class ProtocolReason(StrEnum):
    STALE = "STALE"
    EXPIRED = "EXPIRED"
    CONFLICT = "CONFLICT"
    TERMINAL = "TERMINAL"
    UNKNOWN_TASK = "UNKNOWN_TASK"
    INVALID_EVIDENCE = "INVALID_EVIDENCE"
    WRONG_RUN = "WRONG_RUN"
    WRONG_SENDER = "WRONG_SENDER"


@dataclass(frozen=True, slots=True)
class StatusPayload:
    position: Cell
    state: RobotState
    communication_status: CommunicationStatus = CommunicationStatus.CONNECTED

    def __post_init__(self) -> None:
        cell("position", self.position)
        if not isinstance(self.state, RobotState):
            raise ValueError("state must be RobotState")
        if not isinstance(self.communication_status, CommunicationStatus):
            raise ValueError("communication_status must be CommunicationStatus")


@dataclass(frozen=True, slots=True)
class AnnouncementPayload:
    task: Task
    epoch: int
    bid_deadline: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.task, Task) or self.task.status != TaskState.WAITING:
            raise ValueError("announcement requires a waiting Task description")
        integer("epoch", self.epoch, minimum=1)
        if self.bid_deadline is not None:
            number("bid_deadline", self.bid_deadline)
            if self.bid_deadline <= self.task.created_at:
                raise ValueError("bid deadline must follow task creation")


@dataclass(frozen=True, slots=True)
class BidPayload:
    task_id: str
    epoch: int
    cost: float

    def __post_init__(self) -> None:
        identifier("task_id", self.task_id)
        integer("epoch", self.epoch, minimum=1)
        number("cost", self.cost)


@dataclass(frozen=True, slots=True)
class AwardPayload:
    proposal: LeaseProposal

    def __post_init__(self) -> None:
        if not isinstance(self.proposal, LeaseProposal):
            raise ValueError("award requires a LeaseProposal")


@dataclass(frozen=True, slots=True)
class AcceptPayload:
    proposal: LeaseProposal
    certificate: LeaseCertificate | None = None
    previous: LeaseCertificate | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.proposal, LeaseProposal):
            raise ValueError("accept requires a LeaseProposal")
        if self.certificate is not None and (
            not isinstance(self.certificate, LeaseCertificate)
            or self.certificate.proposal != self.proposal
        ):
            raise ValueError("accept certificate must match proposal")
        if self.previous is not None:
            if not isinstance(self.previous, LeaseCertificate):
                raise ValueError("renewal requires a previous certificate")
            old, new = self.previous.proposal, self.proposal
            if (
                new.task_id != old.task_id
                or new.owner_id != old.owner_id
                or new.proposer_id != new.owner_id
                or new.epoch < old.epoch + 2
                or not old.issued_at <= new.issued_at < old.expires_at
                or new.accept_by > old.expires_at
                or new.expires_at <= old.expires_at
            ):
                raise ValueError(
                    "renewal must extend a live same-owner lease at a newer fenced epoch"
                )


@dataclass(frozen=True, slots=True)
class GrantPayload:
    proposal: LeaseProposal
    voter_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.proposal, LeaseProposal):
            raise ValueError("grant requires a LeaseProposal")
        identifier("voter_id", self.voter_id)


@dataclass(frozen=True, slots=True)
class RejectPayload:
    task_id: str
    epoch: int
    reason: ProtocolReason

    def __post_init__(self) -> None:
        identifier("task_id", self.task_id)
        integer("epoch", self.epoch, minimum=1)
        if not isinstance(self.reason, ProtocolReason):
            raise ValueError("reason must be ProtocolReason")


@dataclass(frozen=True, slots=True)
class ReleasePayload:
    record: OwnershipRecord

    def __post_init__(self) -> None:
        if (
            not isinstance(self.record, OwnershipRecord)
            or self.record.status != TaskState.WAITING
            or self.record.released_by is None
        ):
            raise ValueError("release requires an owner-signed waiting record")


@dataclass(frozen=True, slots=True)
class TerminalPayload:
    intent: TerminalIntent

    def __post_init__(self) -> None:
        if not isinstance(self.intent, TerminalIntent):
            raise ValueError("terminal message requires TerminalIntent")


@dataclass(frozen=True, slots=True)
class TerminalVotePayload:
    intent: TerminalIntent
    voter_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.intent, TerminalIntent):
            raise ValueError("terminal vote requires TerminalIntent")
        identifier("voter_id", self.voter_id)


@dataclass(frozen=True, slots=True)
class SyncPayload:
    records: tuple[OwnershipRecord, ...] = ()
    tasks: tuple[Task, ...] = ()

    def __post_init__(self) -> None:
        for name, values, expected in (
            ("records", self.records, OwnershipRecord),
            ("tasks", self.tasks, Task),
        ):
            if not isinstance(values, tuple) or not all(isinstance(v, expected) for v in values):
                raise ValueError(f"{name} must be an immutable tuple of {expected.__name__}")
        identities("record task IDs", tuple(r.task_id for r in self.records))
        identities("task IDs", tuple(t.id for t in self.tasks))
        if any(t.status != TaskState.WAITING for t in self.tasks):
            raise ValueError("sync tasks are waiting descriptions, not execution snapshots")


type Payload = (
    StatusPayload
    | AnnouncementPayload
    | BidPayload
    | AwardPayload
    | AcceptPayload
    | GrantPayload
    | RejectPayload
    | ReleasePayload
    | TerminalPayload
    | TerminalVotePayload
    | SyncPayload
)

_PAYLOAD_TYPES: dict[MessageType, type[Payload]] = {
    MessageType.HEARTBEAT: StatusPayload,
    MessageType.ROBOT_STATUS: StatusPayload,
    MessageType.TASK_ANNOUNCEMENT: AnnouncementPayload,
    MessageType.TASK_BID: BidPayload,
    MessageType.TASK_AWARD: AwardPayload,
    MessageType.TASK_ACCEPT: AcceptPayload,
    MessageType.OWNERSHIP_GRANT: GrantPayload,
    MessageType.TASK_REJECT: RejectPayload,
    MessageType.TASK_RELEASE: ReleasePayload,
    MessageType.TASK_COMPLETE: TerminalPayload,
    MessageType.TASK_CANCEL: TerminalPayload,
    MessageType.TERMINAL_VOTE: TerminalVotePayload,
    MessageType.OWNERSHIP_SYNC: SyncPayload,
}


@dataclass(frozen=True, slots=True)
class Message:
    """Versioned envelope; recipient_id=None means broadcast (excluding sender)."""

    message_id: str
    sender_id: str
    recipient_id: str | None
    message_type: MessageType
    created_at: float
    payload: Payload
    run_id: str = "run-1"
    correlation_id: str | None = None
    protocol_version: int = 1
    membership_version: int = 1

    def __post_init__(self) -> None:
        for name in ("message_id", "sender_id", "run_id"):
            identifier(name, getattr(self, name))
        for name in ("recipient_id", "correlation_id"):
            value = getattr(self, name)
            if value is not None:
                identifier(name, value)
        number("created_at", self.created_at)
        if not isinstance(self.message_type, MessageType):
            raise ValueError("message_type must be MessageType")
        if not isinstance(self.payload, _PAYLOAD_TYPES[self.message_type]):
            raise ValueError("payload does not match message_type")
        for name in ("protocol_version", "membership_version"):
            integer(name, getattr(self, name), minimum=1)
            if getattr(self, name) != 1:
                raise ValueError(f"unsupported {name}")
        if (
            self.message_type
            in {
                MessageType.TASK_BID,
                MessageType.TASK_ACCEPT,
                MessageType.TASK_REJECT,
                MessageType.OWNERSHIP_GRANT,
                MessageType.TERMINAL_VOTE,
            }
            and self.correlation_id is None
        ):
            raise ValueError("reply messages require correlation_id")
        if isinstance(self.payload, TerminalPayload):
            expected = (
                TaskState.COMPLETED
                if self.message_type == MessageType.TASK_COMPLETE
                else TaskState.FAILED
            )
            if self.payload.intent.status != expected:
                raise ValueError("terminal intent status does not match message_type")

    def to_dict(self) -> dict[str, Any]:
        from robot_fleet.communication.serialization import encode_message

        return encode_message(self)

    def to_json(self) -> str:
        from robot_fleet.communication.serialization import dumps

        return dumps(self)

    @classmethod
    def from_dict(cls, value: object) -> "Message":
        from robot_fleet.communication.serialization import decode_message

        return decode_message(value)

    @classmethod
    def from_json(cls, value: str) -> "Message":
        from robot_fleet.communication.serialization import loads

        return loads(value)
