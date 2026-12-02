"""Seeded, virtual-time routing with no robot or task ownership decisions."""

import asyncio
import math
from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import replace
from enum import StrEnum
from fractions import Fraction
from heapq import heapify, heappop, heappush
from random import Random
from types import MappingProxyType

from robot_fleet.communication.channel import EndpointClosed, EndpointOffline, SendReceipt
from robot_fleet.communication.faults import FaultConfig
from robot_fleet.communication.messages import Message
from robot_fleet.models import DomainEvent, EventKind, RobotState
from robot_fleet.models.events import TRAFFIC_COUNTER_EVENTS, EventValue
from robot_fleet.models.validation import Cell, cell, identifier
from robot_fleet.simulation.clock import VirtualClock


class DropReason(StrEnum):
    PACKET_LOSS = "PACKET_LOSS"
    OUT_OF_RANGE = "OUT_OF_RANGE"
    RECIPIENT_OFFLINE = "RECIPIENT_OFFLINE"
    SENDER_OFFLINE = "SENDER_OFFLINE"
    LINK_BLOCKED = "LINK_BLOCKED"
    INVALID_RECIPIENT = "INVALID_RECIPIENT"
    WRONG_SENDER = "WRONG_SENDER"
    WRONG_RUN = "WRONG_RUN"
    FUTURE_TIMESTAMP = "FUTURE_TIMESTAMP"
    MAILBOX_FULL = "MAILBOX_FULL"
    NETWORK_QUEUE_FULL = "NETWORK_QUEUE_FULL"
    NO_RECIPIENTS = "NO_RECIPIENTS"
    SHUTDOWN = "SHUTDOWN"


class SimulatedEndpoint:
    """One bounded mailbox; asynchronous receive waits for a delivery, not latency."""

    def __init__(
        self, network: "SimulatedNetwork", robot_id: str, position: Cell, state: RobotState
    ) -> None:
        self._network = network
        self._robot_id = robot_id
        self._position = position
        self._state = state
        self._online = True
        self._closed = False
        self._mailbox: deque[Message] = deque()
        self._ready = asyncio.Event()

    @property
    def robot_id(self) -> str:
        return self._robot_id

    @property
    def connected(self) -> bool:
        return (
            not self._closed
            and self._online
            and self._state
            not in {
                RobotState.OFFLINE,
                RobotState.FAILED,
            }
        )

    @property
    def pending(self) -> int:
        return len(self._mailbox)

    async def send(self, message: Message) -> SendReceipt:
        return self._network._send(self.robot_id, message)

    def peek(self) -> tuple[Message, ...]:
        """Inspect received messages without consuming or exposing mutable queues."""
        return tuple(self._mailbox) if self.connected else ()

    def receive_nowait(self) -> Message | None:
        if not self.connected or not self._mailbox:
            return None
        message = self._mailbox.popleft()
        if not self._mailbox:
            self._ready.clear()
        return message

    async def receive(self) -> Message:
        while True:
            if self._closed:
                raise EndpointClosed(self.robot_id)
            if not self.connected:
                raise EndpointOffline(self.robot_id)
            message = self.receive_nowait()
            if message is not None:
                return message
            self._ready.clear()
            await self._ready.wait()

    def _enqueue(self, message: Message) -> None:
        self._mailbox.append(message)
        self._ready.set()


class SimulatedNetwork:
    """Deterministic router: caller advances the clock and explicitly pumps delivery.

    Fixed-seed loss and latency streams are independent. Broadcast copies are
    processed in recipient-ID order, with (due time, insertion sequence) ordering.
    All decisions here concern delivery only. Each agent owns its own protocol.
    """

    def __init__(
        self,
        clock: VirtualClock,
        faults: FaultConfig | None = None,
        *,
        run_id: str = "run-1",
        record_traffic: bool = True,
    ) -> None:
        identifier("run_id", run_id)
        if not isinstance(clock, VirtualClock) or (
            faults is not None and not isinstance(faults, FaultConfig)
        ):
            raise ValueError("network requires VirtualClock and FaultConfig")
        self.clock = clock
        self.faults = FaultConfig() if faults is None else faults
        self.run_id = run_id
        self.record_traffic = record_traffic
        self._loss = Random(self.faults.random_seed)
        self._latency = Random(self.faults.random_seed ^ 0xA5A5)
        self._endpoints: dict[str, SimulatedEndpoint] = {}
        self._blocked: set[tuple[str, str]] = set()
        self._pending: list[tuple[float, int, str, Message]] = []
        self._sequence = 0
        self._events: list[DomainEvent] = []
        self._event_sequence = 0
        self._counts: Counter[EventKind] = Counter()
        self._closed = False
        self._last_tick = clock.ticks

    @property
    def events(self) -> tuple[DomainEvent, ...]:
        return tuple(self._events)

    @property
    def statistics(self) -> Mapping[EventKind, int]:
        return MappingProxyType(dict(self._counts))

    @property
    def pending(self) -> int:
        return len(self._pending)

    def drain_events(self) -> tuple[DomainEvent, ...]:
        result = self.events
        self._events.clear()
        return result

    def _now(self) -> float:
        if self.clock.ticks < self._last_tick:
            raise RuntimeError("close/recreate the network before resetting its clock")
        self._last_tick = self.clock.ticks
        return self.clock.time

    def _log(
        self,
        kind: EventKind,
        *,
        message: Message | None = None,
        recipient: str | None = None,
        reason: DropReason | None = None,
        extra: tuple[tuple[str, EventValue], ...] = (),
    ) -> None:
        self._counts[kind] += 1
        if not self.record_traffic and kind in TRAFFIC_COUNTER_EVENTS:
            return
        details: tuple[tuple[str, EventValue], ...] = (("component", "network"),) + extra
        if message is not None:
            details += (
                ("message_id", message.message_id),
                ("sender_id", message.sender_id),
                ("recipient_id", recipient),
                ("message_type", message.message_type.value),
                ("correlation_id", message.correlation_id),
            )
        if reason is not None:
            details += (("reason", reason.value),)
        self._events.append(
            DomainEvent(self.run_id, self._event_sequence, self._now(), kind, details=details)
        )
        self._event_sequence += 1

    def register(
        self, robot_id: str, position: Cell, state: RobotState = RobotState.IDLE
    ) -> SimulatedEndpoint:
        identifier("robot_id", robot_id)
        cell("position", position)
        if self._closed or robot_id in self._endpoints:
            raise ValueError("network closed or duplicate endpoint ID")
        if not isinstance(state, RobotState):
            raise ValueError("state must be RobotState")
        endpoint = SimulatedEndpoint(self, robot_id, position, state)
        self._endpoints[robot_id] = endpoint
        self._log(
            EventKind.ROBOT_CONNECTED if endpoint.connected else EventKind.ROBOT_DISCONNECTED,
            extra=(("robot_id", robot_id),),
        )
        return endpoint

    def update_position(self, robot_id: str, position: Cell) -> None:
        cell("position", position)
        self._endpoint(robot_id)._position = position

    def _endpoint(self, robot_id: str) -> SimulatedEndpoint:
        if robot_id not in self._endpoints:
            raise ValueError(f"unknown robot: {robot_id}")
        return self._endpoints[robot_id]

    def _reason(self, sender: str, recipient: str) -> DropReason | None:
        if self._closed:
            return DropReason.SHUTDOWN
        if not self._endpoints[sender].connected:
            return DropReason.SENDER_OFFLINE
        if recipient not in self._endpoints:
            return DropReason.INVALID_RECIPIENT
        if not self._endpoints[recipient].connected:
            return DropReason.RECIPIENT_OFFLINE
        if tuple(sorted((sender, recipient))) in self._blocked:
            return DropReason.LINK_BLOCKED
        radius = self.faults.communication_range
        if (
            radius is not None
            and math.dist(self._endpoints[sender]._position, self._endpoints[recipient]._position)
            > radius
        ):
            return DropReason.OUT_OF_RANGE
        return None

    def _send(self, sender: str, message: Message) -> SendReceipt:
        if not isinstance(message, Message):
            raise ValueError("send requires a validated Message")
        reason = (
            DropReason.WRONG_SENDER
            if message.sender_id != sender
            else DropReason.WRONG_RUN
            if message.run_id != self.run_id
            else DropReason.FUTURE_TIMESTAMP
            if message.created_at > self._now()
            else None
        )
        if reason is not None:
            self._log(EventKind.MESSAGE_REJECTED, message=message, reason=reason)
            return SendReceipt(message.message_id, rejected=1)
        recipients = (
            [r for r in sorted(self._endpoints) if r != sender]
            if message.recipient_id is None
            else [message.recipient_id]
        )
        if not recipients:
            self._log(EventKind.MESSAGE_REJECTED, message=message, reason=DropReason.NO_RECIPIENTS)
            return SendReceipt(message.message_id, rejected=1)
        queued = dropped = rejected = 0
        for recipient in recipients:
            self._log(EventKind.MESSAGE_SENT, message=message, recipient=recipient)
            reason = self._reason(sender, recipient)
            if reason is None and self._loss.random() < self.faults.packet_loss_probability:
                reason = DropReason.PACKET_LOSS
            if reason is not None:
                invalid = reason in {
                    DropReason.INVALID_RECIPIENT,
                    DropReason.SENDER_OFFLINE,
                    DropReason.SHUTDOWN,
                }
                self._log(
                    EventKind.MESSAGE_REJECTED if invalid else EventKind.MESSAGE_DROPPED,
                    message=message,
                    recipient=recipient,
                    reason=reason,
                )
                rejected += int(invalid)
                dropped += int(not invalid)
                continue
            if len(self._pending) >= self.faults.pending_capacity:
                self._log(
                    EventKind.MESSAGE_REJECTED,
                    message=message,
                    recipient=recipient,
                    reason=DropReason.NETWORK_QUEUE_FULL,
                )
                rejected += 1
                continue
            latency = self._latency.uniform(self.faults.min_latency, self.faults.max_latency)
            now = self._now()
            due = now if latency == 0 else float(Fraction(str(now)) + Fraction(str(latency)))
            heappush(self._pending, (due, self._sequence, recipient, message))
            self._sequence += 1
            queued += 1
        return SendReceipt(message.message_id, queued, dropped, rejected)

    def pump(self) -> int:
        """Deliver due copies only while running; zero latency still requires pump."""
        now = self._now()
        if not self.clock.running or self._closed:
            return 0
        delivered = 0
        while self._pending and self._pending[0][0] <= now:
            due, _, recipient, message = heappop(self._pending)
            reason = self._reason(message.sender_id, recipient)
            if reason is not None:
                self._log(
                    EventKind.MESSAGE_DROPPED, message=message, recipient=recipient, reason=reason
                )
            elif self._endpoints[recipient].pending >= self.faults.mailbox_capacity:
                self._log(
                    EventKind.MESSAGE_REJECTED,
                    message=message,
                    recipient=recipient,
                    reason=DropReason.MAILBOX_FULL,
                )
            else:
                self._endpoints[recipient]._enqueue(message)
                self._log(
                    EventKind.MESSAGE_DELIVERED,
                    message=message,
                    recipient=recipient,
                    extra=(("scheduled_at", due),),
                )
                delivered += 1
        return delivered

    def _purge(self, robot_id: str | None = None, link: tuple[str, str] | None = None) -> None:
        keep = []
        for pending in sorted(self._pending):
            _, _, recipient, message = pending
            if robot_id is not None and robot_id in {message.sender_id, recipient}:
                reason = (
                    DropReason.RECIPIENT_OFFLINE
                    if recipient == robot_id
                    else DropReason.SENDER_OFFLINE
                )
            elif link is not None and tuple(sorted((message.sender_id, recipient))) == link:
                reason = DropReason.LINK_BLOCKED
            else:
                keep.append(pending)
                continue
            self._log(
                EventKind.MESSAGE_DROPPED, message=message, recipient=recipient, reason=reason
            )
        self._pending = keep
        heapify(self._pending)

    def disconnect_robot(self, robot_id: str) -> None:
        endpoint = self._endpoint(robot_id)
        if not endpoint._online:
            return
        endpoint._online = False
        endpoint._ready.set()
        self._log(EventKind.ROBOT_DISCONNECTED, extra=(("robot_id", robot_id),))
        self._purge(robot_id=robot_id)
        # Already-delivered messages remain in the mailbox; protocol epochs and
        # original timestamps must handle them after reconnect (never refresh age).

    def reconnect_robot(self, robot_id: str) -> None:
        endpoint = self._endpoint(robot_id)
        if self._closed:
            raise ValueError("network closed")
        if endpoint._online:
            return
        endpoint._online = True
        self._log(
            EventKind.ROBOT_CONNECTED if endpoint.connected else EventKind.ROBOT_DISCONNECTED,
            extra=(("robot_id", robot_id), ("state", endpoint._state.value)),
        )

    def set_robot_state(self, robot_id: str, state: RobotState) -> None:
        if not isinstance(state, RobotState):
            raise ValueError("state must be RobotState")
        endpoint = self._endpoint(robot_id)
        before = endpoint.connected
        endpoint._state = state
        if before != endpoint.connected:
            self._log(
                EventKind.ROBOT_CONNECTED if endpoint.connected else EventKind.ROBOT_DISCONNECTED,
                extra=(("robot_id", robot_id),),
            )
            endpoint._ready.set()
            if not endpoint.connected:
                self._purge(robot_id=robot_id)

    def _link(self, a: str, b: str) -> tuple[str, str]:
        self._endpoint(a)
        self._endpoint(b)
        if a == b:
            raise ValueError("link endpoints must differ")
        return min(a, b), max(a, b)

    def block_link(self, robot_a: str, robot_b: str) -> None:
        link = self._link(robot_a, robot_b)
        if link not in self._blocked:
            self._blocked.add(link)
            self._log(EventKind.LINK_DOWN, extra=(("robot_a", link[0]), ("robot_b", link[1])))
            self._purge(link=link)

    def restore_link(self, robot_a: str, robot_b: str) -> None:
        link = self._link(robot_a, robot_b)
        if link in self._blocked:
            self._blocked.remove(link)
            self._log(EventKind.LINK_RESTORED, extra=(("robot_a", link[0]), ("robot_b", link[1])))

    def set_packet_loss(self, probability: float) -> None:
        self.faults = replace(self.faults, packet_loss_probability=probability)

    def set_latency(self, minimum: float, maximum: float) -> None:
        self.faults = replace(self.faults, min_latency=minimum, max_latency=maximum)

    async def close(self) -> None:
        if self._closed:
            return
        for _, _, recipient, message in sorted(self._pending):
            self._log(
                EventKind.MESSAGE_DROPPED,
                message=message,
                recipient=recipient,
                reason=DropReason.SHUTDOWN,
            )
        self._pending.clear()
        self._closed = True
        for endpoint in self._endpoints.values():
            endpoint._closed = True
            endpoint._mailbox.clear()
            endpoint._ready.set()
