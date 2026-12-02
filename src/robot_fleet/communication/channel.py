"""Replaceable agent-facing transport API; adapters own routing, never ownership."""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from robot_fleet.communication.messages import Message
from robot_fleet.models import RobotState
from robot_fleet.models.validation import Cell, identifier, integer


class EndpointClosed(RuntimeError):
    """Receive aborted because the transport was shut down."""


class EndpointOffline(RuntimeError):
    """Receive aborted because the local endpoint was disconnected."""


@dataclass(frozen=True, slots=True)
class SendReceipt:
    """Immediate scheduling results, not an acknowledgement of remote processing."""

    message_id: str
    queued: int = 0
    dropped: int = 0
    rejected: int = 0

    def __post_init__(self) -> None:
        identifier("message_id", self.message_id)
        for name in ("queued", "dropped", "rejected"):
            integer(name, getattr(self, name))


@runtime_checkable
class Endpoint(Protocol):
    @property
    def robot_id(self) -> str: ...

    @property
    def connected(self) -> bool: ...

    @property
    def pending(self) -> int: ...

    async def send(self, message: Message) -> SendReceipt: ...

    def peek(self) -> tuple[Message, ...]: ...

    def receive_nowait(self) -> Message | None: ...

    async def receive(self) -> Message: ...


@runtime_checkable
class Transport(Protocol):
    """Infrastructure registration/lifecycle, separate from the agent-facing API."""

    def register(
        self, robot_id: str, position: Cell, state: RobotState = RobotState.IDLE
    ) -> Endpoint: ...

    async def close(self) -> None: ...
