"""Local peer knowledge derived only from timestamped heartbeat/status messages."""

from dataclasses import dataclass, replace
from enum import StrEnum

from robot_fleet.communication.messages import Message, MessageType, StatusPayload
from robot_fleet.models import CommunicationStatus, RobotState
from robot_fleet.models.validation import Cell, cell, identifier, number
from robot_fleet.task_allocation.records import identities


class PeerState(StrEnum):
    ONLINE = "ONLINE"
    SUSPECTED = "SUSPECTED"
    OFFLINE = "OFFLINE"


@dataclass(frozen=True, slots=True)
class HeartbeatConfig:
    interval: float = 1.0
    suspected_after: float = 3.0
    offline_after: float = 6.0

    def __post_init__(self) -> None:
        for name in ("interval", "suspected_after", "offline_after"):
            number(name, getattr(self, name), positive=True)
        if not self.interval < self.suspected_after < self.offline_after:
            raise ValueError("require heartbeat interval < suspected_after < offline_after")


@dataclass(frozen=True, slots=True)
class PeerView:
    """Immutable local observation; peer liveness is separate from its robot state."""

    peer_id: str
    last_seen: float | None = None
    last_known_position: Cell | None = None
    last_known_state: RobotState | None = None
    communication_status: CommunicationStatus = CommunicationStatus.DISCONNECTED
    liveness: PeerState = PeerState.SUSPECTED

    def __post_init__(self) -> None:
        identifier("peer_id", self.peer_id)
        if self.last_seen is not None:
            number("last_seen", self.last_seen)
        if self.last_known_position is not None:
            cell("last_known_position", self.last_known_position)
        if self.last_known_state is not None and not isinstance(self.last_known_state, RobotState):
            raise ValueError("last_known_state must be RobotState")
        if not isinstance(self.liveness, PeerState):
            raise ValueError("liveness must be PeerState")
        if not isinstance(self.communication_status, CommunicationStatus):
            raise ValueError("communication_status must be CommunicationStatus")


class PeerDirectory:
    """One agent's peer view; liveness is not proof of lease revocation.

    last_seen uses the sender's virtual timestamp, not delayed delivery time.
    Duplicate/older heartbeats cannot make an old peer appear newly alive.
    """

    def __init__(
        self,
        robot_id: str,
        members: tuple[str, ...],
        config: HeartbeatConfig | None = None,
        *,
        created_at: float = 0,
    ) -> None:
        identifier("robot_id", robot_id)
        identities("members", members)
        number("created_at", created_at)
        if robot_id not in members:
            raise ValueError("local robot must belong to membership")
        if config is not None and not isinstance(config, HeartbeatConfig):
            raise ValueError("config must be HeartbeatConfig")
        self.config = HeartbeatConfig() if config is None else config
        self._created_at = created_at
        self._last_refresh = created_at
        self._reported_disconnected: set[str] = set()
        self._views = {p: PeerView(p) for p in members if p != robot_id}

    @property
    def views(self) -> tuple[PeerView, ...]:
        return tuple(self._views[p] for p in sorted(self._views))

    def _state(self, view: PeerView, now: float) -> PeerState:
        if view.last_known_state in {RobotState.FAILED, RobotState.OFFLINE} or (
            view.peer_id in self._reported_disconnected
        ):
            return PeerState.OFFLINE
        age = now - (self._created_at if view.last_seen is None else view.last_seen)
        if age >= self.config.offline_after:
            return PeerState.OFFLINE
        if view.last_seen is None or age >= self.config.suspected_after:
            return PeerState.SUSPECTED
        return PeerState.ONLINE

    def refresh(self, now: float) -> tuple[PeerView, ...]:
        number("now", now)
        if now < self._last_refresh:
            raise ValueError("peer time cannot go backwards")
        self._last_refresh = now
        for peer_id, view in self._views.items():
            state = self._state(view, now)
            if state == view.liveness:
                continue
            self._views[peer_id] = replace(
                view,
                liveness=state,
                communication_status=(
                    CommunicationStatus.CONNECTED
                    if state == PeerState.ONLINE
                    else CommunicationStatus.DISCONNECTED
                ),
            )
        return self.views

    def observe(self, message: Message, now: float) -> bool:
        number("now", now)
        if now < self._last_refresh:
            raise ValueError("peer time cannot go backwards")
        if message.message_type not in {MessageType.HEARTBEAT, MessageType.ROBOT_STATUS}:
            return False
        payload = message.payload
        if not isinstance(payload, StatusPayload) or message.sender_id not in self._views:
            return False
        previous = self._views[message.sender_id]
        if message.created_at > now or (
            previous.last_seen is not None and message.created_at <= previous.last_seen
        ):
            return False
        self._views[message.sender_id] = replace(
            previous,
            last_seen=message.created_at,
            last_known_position=payload.position,
            last_known_state=payload.state,
        )
        if payload.communication_status == CommunicationStatus.DISCONNECTED:
            self._reported_disconnected.add(message.sender_id)
        else:
            self._reported_disconnected.discard(message.sender_id)
        self.refresh(now)
        return True
