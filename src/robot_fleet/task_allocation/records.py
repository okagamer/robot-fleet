"""Immutable ownership evidence, separate from task execution and bidding policy."""

from dataclasses import dataclass

from robot_fleet.models import TaskState
from robot_fleet.models.validation import identifier, integer, number


def identities(name: str, values: tuple[str, ...]) -> None:
    if not isinstance(values, tuple):
        raise ValueError(f"{name} must be an immutable tuple")
    for value in values:
        identifier(name, value)
    if len(set(values)) != len(values) or tuple(sorted(values)) != values:
        raise ValueError(f"{name} must be unique and sorted")


@dataclass(frozen=True, slots=True)
class LeaseProposal:
    """One fixed lease interval; replays never extend its original deadlines."""

    task_id: str
    epoch: int
    proposer_id: str
    owner_id: str
    issued_at: float
    accept_by: float
    expires_at: float

    def __post_init__(self) -> None:
        for name in ("task_id", "proposer_id", "owner_id"):
            identifier(name, getattr(self, name))
        integer("epoch", self.epoch, minimum=1)
        for name in ("issued_at", "accept_by", "expires_at"):
            number(name, getattr(self, name))
        if not self.issued_at < self.accept_by < self.expires_at:
            raise ValueError("require issued_at < accept_by < expires_at")


@dataclass(frozen=True, slots=True)
class LeaseCertificate:
    """Grant attestations from trusted, non-Byzantine members (not signatures)."""

    proposal: LeaseProposal
    voters: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.proposal, LeaseProposal):
            raise ValueError("certificate requires a LeaseProposal")
        identities("voters", self.voters)
        if self.proposal.owner_id not in self.voters:
            raise ValueError("certificate must include the owner's own grant")


@dataclass(frozen=True, slots=True)
class TerminalIntent:
    """Completion/cancellation request that permanently fences accepting voters."""

    certificate: LeaseCertificate
    status: TaskState
    issued_at: float

    def __post_init__(self) -> None:
        if not isinstance(self.certificate, LeaseCertificate):
            raise ValueError("terminal intent requires a certificate")
        if not isinstance(self.status, TaskState) or self.status not in {
            TaskState.COMPLETED,
            TaskState.FAILED,
        }:
            raise ValueError("terminal intent must be COMPLETED or FAILED (cancelled)")
        number("issued_at", self.issued_at)
        proposal = self.certificate.proposal
        if not proposal.issued_at <= self.issued_at < proposal.expires_at:
            raise ValueError("terminal intent must be issued during the lease")


@dataclass(frozen=True, slots=True)
class OwnershipRecord:
    """Certified ownership view, reusing the existing TaskState lifecycle.

    Pending awards/acceptances are not ownership. WAITING epoch zero is discovery;
    WAITING at lease epoch + 1 is an owner release or a proven expiry. Terminal
    records require a second quorum which permanently prohibits future grants.
    """

    task_id: str
    epoch: int = 0
    status: TaskState = TaskState.WAITING
    owner_id: str | None = None
    certificate: LeaseCertificate | None = None
    updated_at: float = 0.0
    released_by: str | None = None
    terminal_voters: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        identifier("task_id", self.task_id)
        integer("epoch", self.epoch)
        number("updated_at", self.updated_at)
        if not isinstance(self.status, TaskState):
            raise ValueError("status must be TaskState")
        for name in ("owner_id", "released_by"):
            value = getattr(self, name)
            if value is not None:
                identifier(name, value)
        identities("terminal_voters", self.terminal_voters)
        if self.certificate is None:
            if (
                self.epoch != 0
                or self.status != TaskState.WAITING
                or self.owner_id is not None
                or self.released_by is not None
                or self.terminal_voters
            ):
                raise ValueError("only initial unowned records may lack a certificate")
            return
        if not isinstance(self.certificate, LeaseCertificate):
            raise ValueError("certificate must be LeaseCertificate")
        proposal = self.certificate.proposal
        if proposal.task_id != self.task_id or self.updated_at < proposal.issued_at:
            raise ValueError("certificate task/timestamp mismatch")
        if self.status == TaskState.WAITING:
            if self.epoch != proposal.epoch + 1 or self.owner_id is not None:
                raise ValueError("release/expiry must clear owner and advance the epoch")
            if self.released_by not in {None, proposal.owner_id}:
                raise ValueError("only the certified owner may release")
            if self.released_by is None and self.updated_at < proposal.expires_at:
                raise ValueError("unilateral recovery must wait for lease expiry")
        elif self.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS}:
            if self.epoch != proposal.epoch or self.owner_id != proposal.owner_id:
                raise ValueError("active ownership must match the certified proposal")
            if self.updated_at >= proposal.expires_at:
                raise ValueError("active ownership must be established before expiry")
        else:
            if self.epoch != proposal.epoch + 1 or self.owner_id != proposal.owner_id:
                raise ValueError("terminal records advance epoch and retain the audited owner")
            if not self.terminal_voters or self.updated_at >= proposal.expires_at:
                raise ValueError("terminal records require votes and an in-lease intent time")
        if self.status not in {TaskState.COMPLETED, TaskState.FAILED} and self.terminal_voters:
            raise ValueError("only terminal records can contain terminal votes")
        if self.status != TaskState.WAITING and self.released_by is not None:
            raise ValueError("only waiting records may have released_by")
