"""Replaceable endpoint API, message schemas, virtual transport and peer liveness."""

from robot_fleet.communication.channel import Endpoint, EndpointClosed, EndpointOffline, SendReceipt
from robot_fleet.communication.faults import FaultConfig
from robot_fleet.communication.messages import Message, MessageType
from robot_fleet.communication.network import DropReason, SimulatedEndpoint, SimulatedNetwork

__all__ = [
    "DropReason",
    "Endpoint",
    "EndpointClosed",
    "EndpointOffline",
    "FaultConfig",
    "Message",
    "MessageType",
    "SendReceipt",
    "SimulatedEndpoint",
    "SimulatedNetwork",
]
