"""Per-robot quorum leases: no global registry, permanent leader or shared allocator."""

from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from robot_fleet.communication.channel import Endpoint
from robot_fleet.communication.liveness import HeartbeatConfig, PeerDirectory
from robot_fleet.communication.messages import (
    AcceptPayload,
    AnnouncementPayload,
    AwardPayload,
    BidPayload,
    GrantPayload,
    Message,
    MessageType,
    Payload,
    ProtocolReason,
    RejectPayload,
    ReleasePayload,
    StatusPayload,
    SyncPayload,
    TerminalPayload,
    TerminalVotePayload,
)
from robot_fleet.models import AuctionConfig, DomainEvent, EventKind, Robot, Task, TaskState
from robot_fleet.models.events import EventValue
from robot_fleet.models.validation import identifier, integer, number
from robot_fleet.simulation.clock import VirtualClock
from robot_fleet.task_allocation.records import (
    LeaseCertificate,
    LeaseProposal,
    OwnershipRecord,
    TerminalIntent,
    identities,
)


@dataclass(frozen=True, slots=True)
class OwnershipConfig:
    """Simulation-time deadlines. Heartbeats never override voter reservations."""

    accept_timeout: float = 3.0
    lease_duration: float = 15.0
    retry_interval: float = 1.0
    sync_interval: float = 2.0
    deduplication_capacity: int = 4096
    heartbeat: HeartbeatConfig = field(default_factory=HeartbeatConfig)

    def __post_init__(self) -> None:
        for name in ("accept_timeout", "lease_duration", "retry_interval", "sync_interval"):
            number(name, getattr(self, name), positive=True)
        integer("deduplication_capacity", self.deduplication_capacity, minimum=1)
        if not self.retry_interval < self.accept_timeout < self.lease_duration:
            raise ValueError("require retry_interval < accept_timeout < lease_duration")
        if not isinstance(self.heartbeat, HeartbeatConfig):
            raise ValueError("heartbeat must be HeartbeatConfig")

    @classmethod
    def from_auction(cls, config: AuctionConfig) -> "OwnershipConfig":
        """Use the configured grant, lease and retry timers. The auction manages its bid window."""
        return cls(
            accept_timeout=config.grant_timeout,
            lease_duration=config.lease_duration,
            retry_interval=config.retry_delay,
        )

    def validate_latency_budget(self, max_latency: float, tick_duration: float) -> None:
        """Reject a deadline too short for award/request/grant in loss-free ticks.

        This is a liveness budget, not a safety assumption; arbitrary loss can
        still prevent completion. The ownership algorithm remains safe on timeout.
        """
        number("max_latency", max_latency)
        number("tick_duration", tick_duration, positive=True)
        if self.accept_timeout <= 3 * (max_latency + tick_duration):
            raise ValueError("accept_timeout must exceed three latency + tick budgets")


class OwnershipNode:
    """One robot's local protocol, stepped explicitly by an asyncio caller.

    Keep this object (including reservations/terminal fences) across disconnects.
    A new run must use new nodes, endpoints and run ID. The node never reads peer
    objects or network fault flags; it sees only its endpoint and received evidence.
    """

    def __init__(
        self,
        robot: Robot,
        endpoint: Endpoint,
        clock: VirtualClock,
        members: tuple[str, ...],
        *,
        run_id: str = "run-1",
        config: OwnershipConfig | None = None,
        on_message: Callable[[Message], None] | None = None,
        candidate_filter: Callable[[LeaseProposal], bool] | None = None,
    ) -> None:
        identities("members", members)
        identifier("run_id", run_id)
        if (
            not isinstance(robot, Robot)
            or not isinstance(clock, VirtualClock)
            or not isinstance(endpoint, Endpoint)
            or (config is not None and not isinstance(config, OwnershipConfig))
        ):
            raise ValueError("node requires Robot, Endpoint, VirtualClock and OwnershipConfig")
        if not members or robot.id not in members or endpoint.robot_id != robot.id:
            raise ValueError("robot/endpoint must belong to fixed membership")
        self.robot = robot
        self.endpoint = endpoint
        self.clock = clock
        self.members = members
        self.run_id = run_id
        self.config = OwnershipConfig() if config is None else config
        self.peers = PeerDirectory(robot.id, members, self.config.heartbeat, created_at=clock.time)
        self._tasks: dict[str, Task] = {}
        self._records: dict[str, OwnershipRecord] = {}
        self._floor: dict[str, int] = {}
        self._rounds: dict[str, int] = {}
        self._bids: dict[tuple[str, int], dict[str, float]] = {}
        self._offers: dict[str, LeaseProposal] = {}
        self._renewals: dict[str, AcceptPayload] = {}
        self._on_message = on_message
        self._candidate_filter = candidate_filter
        self._execution_not_before = 0.0
        self._abandoned_proposals: set[LeaseProposal] = set()
        self._reservations: dict[str, LeaseProposal] = {}
        self._grants: dict[LeaseProposal, set[str]] = {}
        self._terminal_fences: dict[str, TerminalIntent] = {}
        self._terminal_votes: dict[TerminalIntent, set[str]] = {}
        self._pending_terminal: dict[str, TerminalIntent] = {}
        self._seen: OrderedDict[tuple[str, str], Message] = OrderedDict()
        self._events: list[DomainEvent] = []
        self._event_sequence = 0
        self._message_sequence = 0
        self._last_heartbeat = self._last_sync = self._last_retry = float("-inf")

    @property
    def ownership(self) -> Mapping[str, OwnershipRecord]:
        return MappingProxyType(dict(self._records))

    @property
    def tasks(self) -> Mapping[str, Task]:
        return MappingProxyType(dict(self._tasks))

    @property
    def reservations(self) -> Mapping[str, LeaseProposal]:
        return MappingProxyType(dict(self._reservations))

    @property
    def events(self) -> tuple[DomainEvent, ...]:
        return tuple(self._events)

    def events_since(self, offset: int) -> tuple[DomainEvent, ...]:
        """Read an immutable event suffix without copying earlier history."""
        if type(offset) is not int or offset < 0:
            raise ValueError("event offset must be a nonnegative integer")
        return tuple(self._events[offset:])

    @property
    def quorum(self) -> int:
        return len(self.members) // 2 + 1

    def _log(
        self,
        kind: EventKind,
        task_id: str | None = None,
        details: tuple[tuple[str, EventValue], ...] = (),
    ) -> None:
        self._events.append(
            DomainEvent(
                self.run_id,
                self._event_sequence,
                self.clock.time,
                kind,
                robot_id=self.robot.id,
                task_id=task_id,
                details=(("component", f"protocol:{self.robot.id}"),) + details,
            )
        )
        self._event_sequence += 1

    def _ignored(self, reason: ProtocolReason, task_id: str | None = None) -> None:
        self._log(EventKind.MESSAGE_REJECTED, task_id, (("reason", reason.value),))

    def _certificate_valid(self, certificate: LeaseCertificate) -> bool:
        proposal = certificate.proposal
        return (
            proposal.owner_id in self.members
            and proposal.proposer_id in self.members
            and len(certificate.voters) >= self.quorum
            and set(certificate.voters) <= set(self.members)
        )

    def valid_owner(self, task_id: str) -> str | None:
        """Return locally certified unexpired owner; stale view is never perpetual."""
        record = self._records.get(task_id)
        if (
            record is None
            or record.status not in {TaskState.ASSIGNED, TaskState.IN_PROGRESS}
            or record.certificate is None
            or self.clock.time >= record.certificate.proposal.expires_at
        ):
            return None
        return record.owner_id

    def owns(self, task_id: str) -> bool:
        """Execution guard, including disconnect, terminal fences and explicit abandonment."""
        record = self._records.get(task_id)
        return (
            self.endpoint.connected
            and self.valid_owner(task_id) == self.robot.id
            and task_id not in self._terminal_fences
            and record is not None
            and record.certificate is not None
            and record.certificate.proposal.issued_at >= self._execution_not_before
            and record.certificate.proposal not in self._abandoned_proposals
        )

    @property
    def pending_acceptance(self) -> bool:
        return bool(self._offers)

    def renewal_pending(self, task_id: str) -> bool:
        return task_id in self._renewals

    def suspend_execution(self) -> None:
        """Abandon local execution without freeing any voter reservations."""
        self._execution_not_before = self.clock.time
        self._abandoned_proposals.update(
            record.certificate.proposal
            for record in self._records.values()
            if record.certificate is not None
            and record.certificate.proposal.owner_id == self.robot.id
        )
        self._abandoned_proposals.update(self._offers.values())
        self._abandoned_proposals.update(request.proposal for request in self._renewals.values())
        self._abandoned_proposals.update(
            proposal
            for proposal in self._reservations.values()
            if proposal.owner_id == self.robot.id
        )
        self._offers.clear()
        self._renewals.clear()

    async def renew(self, task_id: str) -> Message | None:
        """Request a newer, same-owner lease through the existing acceptance/grant flow."""
        self._available_task(task_id)
        if not self.owns(task_id):
            raise ValueError("renewal requires live local ownership")
        if task_id in self._renewals:
            return None
        previous = self._records[task_id].certificate
        assert previous is not None
        now = self.clock.time
        proposal = LeaseProposal(
            task_id,
            max(previous.proposal.epoch + 2, self.next_epoch(task_id)),
            self.robot.id,
            self.robot.id,
            now,
            min(now + self.config.accept_timeout, previous.proposal.expires_at),
            max(
                now + self.config.lease_duration,
                previous.proposal.expires_at + self.clock.tick_duration,
            ),
        )
        request = AcceptPayload(proposal, previous=previous)
        self._renewals[task_id] = request
        return await self._emit(
            MessageType.TASK_ACCEPT, request, correlation=f"renew:{task_id}:{proposal.epoch}"
        )

    def next_epoch(self, task_id: str) -> int:
        return max(self._floor.get(task_id, 0), self._rounds.get(task_id, 0)) + 1

    def bids(self, task_id: str, epoch: int | None = None) -> tuple[tuple[float, str], ...]:
        round_id = self._rounds.get(task_id, 1) if epoch is None else epoch
        return tuple(
            sorted(
                (cost, robot_id)
                for robot_id, cost in self._bids.get((task_id, round_id), {}).items()
            )
        )

    def learn_task(self, task: Task) -> None:
        """Update a local replica; remote discovery still requires announcements/sync."""
        if (
            not isinstance(task, Task)
            or task.status != TaskState.WAITING
            or task.created_at > self.clock.time
            or not self._learn(task)
        ):
            raise ValueError("invalid or conflicting task metadata")

    def _learn(self, task: Task) -> bool:
        old = self._tasks.get(task.id)
        if old is not None and old != task:
            if (old.position, old.priority, old.created_at, old.service_duration) != (
                task.position,
                task.priority,
                task.created_at,
                task.service_duration,
            ):
                self._ignored(ProtocolReason.CONFLICT, task.id)
                return False
            if task.version <= old.version:
                return True
        self._tasks[task.id] = task
        self._records.setdefault(task.id, OwnershipRecord(task.id, updated_at=task.created_at))
        return True

    def _merge(self, record: OwnershipRecord) -> bool:
        """Only certified evidence can supersede views; higher integers are not authority."""
        certificate = record.certificate
        if record.updated_at > self.clock.time or (
            certificate is not None and not self._certificate_valid(certificate)
        ):
            self._ignored(ProtocolReason.INVALID_EVIDENCE, record.task_id)
            return False
        terminal = record.status in {TaskState.COMPLETED, TaskState.FAILED}
        if terminal and (
            len(record.terminal_voters) < self.quorum
            or not set(record.terminal_voters) <= set(self.members)
            or record.owner_id not in record.terminal_voters
        ):
            self._ignored(ProtocolReason.INVALID_EVIDENCE, record.task_id)
            return False
        current = self._records.get(record.task_id)
        if current is not None:
            if current == record:
                return False
            if current.status in {TaskState.COMPLETED, TaskState.FAILED}:
                self._ignored(ProtocolReason.TERMINAL, record.task_id)
                return False
            if not terminal:
                if record.epoch < current.epoch:
                    self._ignored(ProtocolReason.STALE, record.task_id)
                    return False
                if record.epoch == current.epoch:
                    advancing = (
                        current.status == TaskState.ASSIGNED
                        and record.status == TaskState.IN_PROGRESS
                        and current.certificate == certificate
                    )
                    if not advancing:
                        self._ignored(ProtocolReason.STALE, record.task_id)
                        return False
                if (
                    self.valid_owner(record.task_id) is not None
                    and record.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS}
                    and current.certificate != certificate
                    and not (
                        current.owner_id == record.owner_id
                        and current.certificate is not None
                        and certificate is not None
                        and certificate.proposal.expires_at
                        > current.certificate.proposal.expires_at
                        and certificate.proposal.issued_at >= current.certificate.proposal.issued_at
                    )
                ):
                    self._ignored(ProtocolReason.CONFLICT, record.task_id)
                    return False
        if (
            current is not None
            and current.status == TaskState.IN_PROGRESS
            and record.status == TaskState.ASSIGNED
            and current.owner_id == record.owner_id
            and record.epoch > current.epoch
        ):
            record = replace(record, status=TaskState.IN_PROGRESS)
        if terminal and certificate is not None:
            self._renewals.pop(record.task_id, None)
            self._offers.pop(record.task_id, None)
            self._pending_terminal.pop(record.task_id, None)
            self._terminal_fences[record.task_id] = TerminalIntent(
                certificate,
                record.status,
                record.updated_at,
            )
        self._records[record.task_id] = record
        pending = self._offers.get(record.task_id)
        if pending is not None and record.status not in {TaskState.ASSIGNED, TaskState.IN_PROGRESS}:
            if pending.epoch <= record.epoch:
                self._offers.pop(record.task_id)
        self._floor[record.task_id] = max(self._floor.get(record.task_id, 0), record.epoch)
        self._log(
            EventKind.OWNERSHIP_CHANGED,
            record.task_id,
            (
                ("epoch", record.epoch),
                ("status", record.status.value),
                ("owner_id", record.owner_id),
            ),
        )
        return True

    async def _emit(
        self,
        kind: MessageType,
        payload: Payload,
        *,
        recipient: str | None = None,
        correlation: str | None = None,
    ) -> Message:
        message = Message(
            f"{self.run_id}:{self.robot.id}:{self._message_sequence}",
            self.robot.id,
            recipient,
            kind,
            self.clock.time,
            payload,
            self.run_id,
            correlation,
        )
        self._message_sequence += 1
        if recipient != self.robot.id:
            await self.endpoint.send(message)
        if recipient is None or recipient == self.robot.id:
            await self.handle(message)  # Local loopback, not a hidden reliable peer channel.
        return message

    def _available_task(self, task_id: str) -> None:
        if task_id not in self._tasks or not self.endpoint.connected or not self.clock.running:
            raise ValueError("unknown task, local endpoint offline or clock paused")
        if self._records[task_id].status in {TaskState.COMPLETED, TaskState.FAILED}:
            raise ValueError("terminal tasks cannot be reclaimed")

    async def announce(self, task: Task, *, bid_deadline: float | None = None) -> Message:
        if (
            not self.endpoint.connected
            or not self.clock.running
            or task.status != TaskState.WAITING
            or task.created_at > self.clock.time
        ):
            raise ValueError(
                "announcement requires an online node and already-created waiting task"
            )
        if not self._learn(task):
            raise ValueError("conflicting task description")
        self._available_task(task.id)
        epoch = self.next_epoch(task.id)
        return await self._emit(
            MessageType.TASK_ANNOUNCEMENT, AnnouncementPayload(task, epoch, bid_deadline)
        )

    async def bid(self, task_id: str, cost: float, *, epoch: int | None = None) -> Message:
        self._available_task(task_id)
        epoch = self._rounds.get(task_id, self.next_epoch(task_id)) if epoch is None else epoch
        return await self._emit(
            MessageType.TASK_BID, BidPayload(task_id, epoch, cost), correlation=f"{task_id}:{epoch}"
        )

    async def award(
        self, task_id: str, owner_id: str | None = None, *, epoch: int | None = None
    ) -> Message:
        """Award an explicit policy winner, or select from existing scalar bids."""
        self._available_task(task_id)
        explicit = epoch is not None
        epoch = self._rounds.get(task_id, self.next_epoch(task_id)) if epoch is None else epoch
        if epoch <= self._floor.get(task_id, 0):
            if explicit:
                raise ValueError("auction epoch is already fenced")
            epoch = self.next_epoch(task_id)
        if owner_id is None:
            bids = self.bids(task_id, epoch)
            if not bids:
                raise ValueError("no bids for this epoch")
            owner_id = bids[0][1]
        if owner_id not in self.members:
            raise ValueError("owner must belong to membership")
        now = self.clock.time
        proposal = LeaseProposal(
            task_id,
            epoch,
            self.robot.id,
            owner_id,
            now,
            now + self.config.accept_timeout,
            now + self.config.lease_duration,
        )
        return await self._emit(MessageType.TASK_AWARD, AwardPayload(proposal))

    async def synchronize(self, recipient_id: str | None = None) -> Message:
        return await self._emit(
            MessageType.OWNERSHIP_SYNC,
            SyncPayload(
                tuple(self._records[t] for t in sorted(self._records)),
                tuple(self._tasks[t] for t in sorted(self._tasks)),
            ),
            recipient=recipient_id,
        )

    async def release(self, task_id: str) -> Message:
        self._available_task(task_id)
        if not self.owns(task_id):
            raise ValueError("only the valid local owner may release")
        current = self._records[task_id]
        certificate = current.certificate
        assert certificate is not None
        record = OwnershipRecord(
            task_id,
            certificate.proposal.epoch + 1,
            TaskState.WAITING,
            certificate=certificate,
            updated_at=self.clock.time,
            released_by=self.robot.id,
        )
        self._renewals.pop(task_id, None)
        return await self._emit(MessageType.TASK_RELEASE, ReleasePayload(record))

    async def start(self, task_id: str) -> None:
        self._available_task(task_id)
        if not self.owns(task_id):
            raise ValueError("start requires a valid local lease")
        current = self._records[task_id]
        self._merge(replace(current, status=TaskState.IN_PROGRESS, updated_at=self.clock.time))
        await self.synchronize()

    async def finish(self, task_id: str, *, cancel: bool = False) -> Message:
        """Stop execution locally and collect permanent terminal fences from a quorum."""
        self._available_task(task_id)
        if not self.owns(task_id):
            raise ValueError("terminal operation requires valid local ownership")
        certificate = self._records[task_id].certificate
        assert certificate is not None
        intent = TerminalIntent(
            certificate, TaskState.FAILED if cancel else TaskState.COMPLETED, self.clock.time
        )
        self._renewals.pop(task_id, None)
        self._pending_terminal[task_id] = intent
        return await self._emit(
            MessageType.TASK_CANCEL if cancel else MessageType.TASK_COMPLETE,
            TerminalPayload(intent),
        )

    async def _decline(
        self, message: Message, proposal: LeaseProposal, reason: ProtocolReason
    ) -> None:
        self._ignored(reason, proposal.task_id)
        await self._emit(
            MessageType.TASK_REJECT,
            RejectPayload(proposal.task_id, proposal.epoch, reason),
            recipient=message.sender_id,
            correlation=message.message_id,
        )

    def _proposal_reason(self, proposal: LeaseProposal) -> ProtocolReason | None:
        task_id = proposal.task_id
        if task_id not in self._tasks:
            return ProtocolReason.UNKNOWN_TASK
        if proposal.owner_id not in self.members or proposal.proposer_id not in self.members:
            return ProtocolReason.WRONG_SENDER
        if task_id in self._terminal_fences or self._records[task_id].status in {
            TaskState.COMPLETED,
            TaskState.FAILED,
        }:
            return ProtocolReason.TERMINAL
        if not proposal.issued_at <= self.clock.time < proposal.accept_by:
            return ProtocolReason.EXPIRED
        if proposal.epoch < self._floor.get(task_id, 0):
            return ProtocolReason.STALE
        return None

    async def _award_received(self, message: Message, proposal: LeaseProposal) -> None:
        reason = self._proposal_reason(proposal)
        if message.sender_id != proposal.proposer_id:
            reason = ProtocolReason.WRONG_SENDER
        if reason is not None:
            await self._decline(message, proposal, reason)
            return
        if proposal.owner_id != self.robot.id:
            return  # No voter can grant before the candidate's explicit acceptance request.
        if proposal.issued_at < self._execution_not_before or proposal in self._abandoned_proposals:
            await self._decline(message, proposal, ProtocolReason.STALE)
            return
        if (
            self._candidate_filter is not None
            and self._offers.get(proposal.task_id) != proposal
            and not self._candidate_filter(proposal)
        ):
            await self._decline(message, proposal, ProtocolReason.CONFLICT)
            return
        if any(self.owns(t) for t in self._records if t != proposal.task_id) or any(
            p.task_id != proposal.task_id and self.clock.time < p.accept_by
            for p in self._offers.values()
        ):
            await self._decline(message, proposal, ProtocolReason.CONFLICT)
            return
        current = self._records[proposal.task_id]
        if current.certificate is not None and current.certificate.proposal == proposal:
            if current.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS}:
                await self._emit(
                    MessageType.TASK_ACCEPT,
                    AcceptPayload(proposal, current.certificate),
                    recipient=message.sender_id,
                    correlation=message.message_id,
                )
                return
        pending = self._offers.get(proposal.task_id)
        if (
            pending is not None
            and pending != proposal
            and self.clock.time < pending.accept_by
            and proposal.epoch <= pending.epoch
        ):
            await self._decline(message, proposal, ProtocolReason.CONFLICT)
            return
        self._offers[proposal.task_id] = proposal
        await self._emit(
            MessageType.TASK_ACCEPT, AcceptPayload(proposal), correlation=message.message_id
        )

    async def _renewal_received(self, message: Message, payload: AcceptPayload) -> None:
        previous, proposal = payload.previous, payload.proposal
        assert previous is not None
        if not self._certificate_valid(previous) or proposal.task_id not in self._tasks:
            await self._decline(message, proposal, ProtocolReason.INVALID_EVIDENCE)
            return
        if payload.certificate is not None:
            if self.clock.time >= proposal.expires_at:
                self._ignored(ProtocolReason.EXPIRED, proposal.task_id)
                return
            changed = self._merge(
                OwnershipRecord(
                    proposal.task_id,
                    proposal.epoch,
                    TaskState.ASSIGNED,
                    proposal.owner_id,
                    payload.certificate,
                    self.clock.time,
                )
            )
            if changed:
                self._log(
                    EventKind.LEASE_RENEWED,
                    proposal.task_id,
                    (("epoch", proposal.epoch), ("expires_at", proposal.expires_at)),
                )
            return
        reason = self._proposal_reason(proposal)
        if self.clock.time >= previous.proposal.expires_at:
            reason = ProtocolReason.EXPIRED
        reserved = self._reservations.get(proposal.task_id)
        if reason is None and reserved != proposal:
            if (
                reserved is not None
                and self.clock.time < reserved.expires_at
                and (
                    reserved.owner_id != proposal.owner_id
                    or reserved.epoch >= proposal.epoch
                    or reserved.expires_at >= proposal.expires_at
                    or reserved.issued_at > proposal.issued_at
                )
            ):
                reason = ProtocolReason.CONFLICT
            elif proposal.epoch <= self._floor.get(proposal.task_id, 0):
                reason = ProtocolReason.STALE
        if reason is not None:
            await self._decline(message, proposal, reason)
            return
        self._reservations[proposal.task_id] = proposal
        self._floor[proposal.task_id] = max(self._floor.get(proposal.task_id, 0), proposal.epoch)
        await self._emit(
            MessageType.OWNERSHIP_GRANT,
            GrantPayload(proposal, self.robot.id),
            recipient=proposal.owner_id,
            correlation=message.message_id,
        )

    async def _accept_received(self, message: Message, payload: AcceptPayload) -> None:
        proposal = payload.proposal
        if message.sender_id != proposal.owner_id:
            await self._decline(message, proposal, ProtocolReason.WRONG_SENDER)
            return
        if payload.previous is not None:
            await self._renewal_received(message, payload)
            return
        if payload.certificate is not None:
            if self.clock.time >= proposal.expires_at:
                self._ignored(ProtocolReason.EXPIRED, proposal.task_id)
                return
            self._merge(
                OwnershipRecord(
                    proposal.task_id,
                    proposal.epoch,
                    TaskState.ASSIGNED,
                    proposal.owner_id,
                    payload.certificate,
                    self.clock.time,
                )
            )
            return
        reason = self._proposal_reason(proposal)
        reserved = self._reservations.get(proposal.task_id)
        if reason is None and reserved != proposal:
            if reserved is not None and self.clock.time < reserved.expires_at:
                reason = ProtocolReason.CONFLICT
            elif proposal.epoch <= self._floor.get(proposal.task_id, 0):
                reason = ProtocolReason.STALE
        if reason is not None:
            await self._decline(message, proposal, reason)
            return
        self._reservations[proposal.task_id] = proposal
        self._floor[proposal.task_id] = max(self._floor.get(proposal.task_id, 0), proposal.epoch)
        await self._emit(
            MessageType.OWNERSHIP_GRANT,
            GrantPayload(proposal, self.robot.id),
            recipient=proposal.owner_id,
            correlation=message.message_id,
        )

    async def _grant_received(self, message: Message, payload: GrantPayload) -> None:
        proposal = payload.proposal
        renewal = self._renewals.get(proposal.task_id)
        if renewal is not None and renewal.proposal == proposal:
            if (
                payload.voter_id != message.sender_id
                or proposal.owner_id != self.robot.id
                or self.clock.time >= proposal.accept_by
                or not self.owns(proposal.task_id)
            ):
                self._ignored(ProtocolReason.STALE, proposal.task_id)
                return
            votes = self._grants.setdefault(proposal, set())
            votes.add(payload.voter_id)
            if len(votes) >= self.quorum and self.robot.id in votes:
                self._renewals.pop(proposal.task_id, None)
                await self._emit(
                    MessageType.TASK_ACCEPT,
                    AcceptPayload(
                        proposal, LeaseCertificate(proposal, tuple(sorted(votes))), renewal.previous
                    ),
                    correlation=message.message_id,
                )
            return
        if (
            payload.voter_id != message.sender_id
            or proposal.owner_id != self.robot.id
            or self._offers.get(proposal.task_id) != proposal
            or self.clock.time >= proposal.accept_by
        ):
            self._ignored(ProtocolReason.STALE, proposal.task_id)
            return
        voters = self._grants.setdefault(proposal, set())
        voters.add(payload.voter_id)
        if len(voters) >= self.quorum and self.robot.id in voters:
            certificate = LeaseCertificate(proposal, tuple(sorted(voters)))
            self._offers.pop(proposal.task_id, None)
            await self._emit(
                MessageType.TASK_ACCEPT,
                AcceptPayload(proposal, certificate),
                correlation=message.message_id,
            )

    async def _terminal_received(self, message: Message, intent: TerminalIntent) -> None:
        proposal = intent.certificate.proposal
        old = self._terminal_fences.get(proposal.task_id)
        if message.sender_id != proposal.owner_id or not self._certificate_valid(
            intent.certificate
        ):
            self._ignored(ProtocolReason.INVALID_EVIDENCE, proposal.task_id)
            return
        if old is not None and old != intent:
            self._ignored(ProtocolReason.CONFLICT, proposal.task_id)
            return
        if old is None:
            if self.clock.time >= proposal.expires_at or intent.issued_at > self.clock.time:
                self._ignored(ProtocolReason.EXPIRED, proposal.task_id)
                return
            reserved = self._reservations.get(proposal.task_id)
            if (
                reserved is not None
                and reserved != proposal
                and self.clock.time < reserved.expires_at
                and reserved.owner_id != proposal.owner_id
            ):
                self._ignored(ProtocolReason.CONFLICT, proposal.task_id)
                return
            if self._floor.get(proposal.task_id, 0) > proposal.epoch and not (
                reserved is not None
                and reserved.owner_id == proposal.owner_id
                and self._floor[proposal.task_id] <= reserved.epoch
            ):
                self._ignored(ProtocolReason.STALE, proposal.task_id)
                return
            self._terminal_fences[proposal.task_id] = intent
        await self._emit(
            MessageType.TERMINAL_VOTE,
            TerminalVotePayload(intent, self.robot.id),
            recipient=proposal.owner_id,
            correlation=message.message_id,
        )

    async def _terminal_vote_received(self, message: Message, payload: TerminalVotePayload) -> None:
        intent = payload.intent
        proposal = intent.certificate.proposal
        if (
            payload.voter_id != message.sender_id
            or self._pending_terminal.get(proposal.task_id) != intent
        ):
            self._ignored(ProtocolReason.STALE, proposal.task_id)
            return
        votes = self._terminal_votes.setdefault(intent, set())
        votes.add(payload.voter_id)
        if len(votes) >= self.quorum and self.robot.id in votes:
            record = OwnershipRecord(
                proposal.task_id,
                proposal.epoch + 1,
                intent.status,
                proposal.owner_id,
                intent.certificate,
                intent.issued_at,
                terminal_voters=tuple(sorted(votes)),
            )
            self._merge(record)
            self._pending_terminal.pop(proposal.task_id, None)
            await self.synchronize()

    async def handle(self, message: Message) -> None:
        """Process one received message using only local state and trusted evidence."""
        if not self.clock.running or not self.endpoint.connected:
            return
        if (
            message.run_id != self.run_id
            or message.sender_id not in self.members
            or message.recipient_id not in {None, self.robot.id}
            or message.created_at > self.clock.time
        ):
            self._ignored(ProtocolReason.WRONG_RUN)
            return
        key = (message.sender_id, message.message_id)
        if key in self._seen:
            if self._seen[key] != message:
                self._ignored(ProtocolReason.INVALID_EVIDENCE)
            return
        self._seen[key] = message
        while len(self._seen) > self.config.deduplication_capacity:
            self._seen.popitem(last=False)
        payload = message.payload
        if isinstance(payload, StatusPayload):
            previous = {p.peer_id: p.liveness for p in self.peers.views}
            self.peers.observe(message, self.clock.time)
            for peer in self.peers.views:
                if peer.liveness != previous[peer.peer_id]:
                    self._log(
                        EventKind.PEER_STATE_CHANGED,
                        details=(
                            ("peer_id", peer.peer_id),
                            ("liveness", peer.liveness.value),
                        ),
                    )
        elif isinstance(payload, AnnouncementPayload):
            if self._learn(payload.task):
                self._rounds[payload.task.id] = max(
                    self._rounds.get(payload.task.id, 0), payload.epoch
                )
        elif isinstance(payload, BidPayload):
            if payload.task_id not in self._tasks or payload.epoch <= self._floor.get(
                payload.task_id, 0
            ):
                self._ignored(ProtocolReason.STALE, payload.task_id)
            else:
                bids = self._bids.setdefault((payload.task_id, payload.epoch), {})
                bids[message.sender_id] = min(
                    bids.get(message.sender_id, payload.cost), payload.cost
                )
        elif isinstance(payload, AwardPayload):
            await self._award_received(message, payload.proposal)
        elif isinstance(payload, AcceptPayload):
            await self._accept_received(message, payload)
        elif isinstance(payload, GrantPayload):
            await self._grant_received(message, payload)
        elif isinstance(payload, TerminalPayload):
            await self._terminal_received(message, payload.intent)
        elif isinstance(payload, TerminalVotePayload):
            await self._terminal_vote_received(message, payload)
        elif isinstance(payload, ReleasePayload):
            if message.sender_id != payload.record.released_by:
                self._ignored(ProtocolReason.WRONG_SENDER, payload.record.task_id)
            else:
                self._merge(payload.record)
        elif isinstance(payload, SyncPayload):
            for task in payload.tasks:
                self._learn(task)
            for record in payload.records:
                if record.task_id in self._tasks:
                    self._merge(record)
        elif isinstance(payload, RejectPayload):
            self._ignored(payload.reason, payload.task_id)
        if self._on_message is not None:
            self._on_message(message)

    async def process_inbox(self, max_messages: int = 256) -> int:
        integer("max_messages", max_messages, minimum=1)
        processed = 0
        if not self.clock.running:
            return processed
        while processed < max_messages:
            message = self.endpoint.receive_nowait()
            if message is None:
                break
            await self.handle(message)
            processed += 1
        return processed

    async def tick(self) -> None:
        """Maintain local timers; callers need no hidden global failure oracle."""
        if not self.clock.running:
            return
        now = self.clock.time
        previous = {p.peer_id: p.liveness for p in self.peers.views}
        for peer in self.peers.refresh(now):
            if peer.liveness != previous[peer.peer_id]:
                self._log(
                    EventKind.PEER_STATE_CHANGED,
                    details=(
                        ("peer_id", peer.peer_id),
                        ("liveness", peer.liveness.value),
                    ),
                )
        for task_id, record in tuple(self._records.items()):
            if record.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS}:
                certificate = record.certificate
                assert certificate is not None
                if now >= certificate.proposal.expires_at:
                    self._merge(
                        OwnershipRecord(
                            task_id,
                            certificate.proposal.epoch + 1,
                            certificate=certificate,
                            updated_at=certificate.proposal.expires_at,
                        )
                    )
        for task_id, proposal in tuple(self._offers.items()):
            if now >= proposal.accept_by:
                self._offers.pop(task_id)
                self._ignored(ProtocolReason.EXPIRED, task_id)
        for task_id, request in tuple(self._renewals.items()):
            if now >= request.proposal.accept_by:
                self._renewals.pop(task_id, None)
                self._ignored(ProtocolReason.EXPIRED, task_id)
        if not self.endpoint.connected:
            return
        if now - self._last_heartbeat >= self.config.heartbeat.interval:
            self._last_heartbeat = now
            await self._emit(
                MessageType.HEARTBEAT,
                StatusPayload(
                    self.robot.position,
                    self.robot.state,
                    self.robot.communication_status,
                ),
            )
        if now - self._last_sync >= self.config.sync_interval:
            self._last_sync = now
            await self.synchronize()
        if now - self._last_retry >= self.config.retry_interval:
            self._last_retry = now
            for proposal in tuple(self._offers.values()):
                await self._emit(
                    MessageType.TASK_ACCEPT,
                    AcceptPayload(proposal),
                    correlation=f"{proposal.task_id}:{proposal.epoch}",
                )
            for request in tuple(self._renewals.values()):
                await self._emit(
                    MessageType.TASK_ACCEPT,
                    request,
                    correlation=f"renew:{request.proposal.task_id}:{request.proposal.epoch}",
                )
            for intent in tuple(self._pending_terminal.values()):
                await self._emit(
                    MessageType.TASK_CANCEL
                    if intent.status == TaskState.FAILED
                    else MessageType.TASK_COMPLETE,
                    TerminalPayload(intent),
                )
