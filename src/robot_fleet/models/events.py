"""Immutable domain-event envelopes for future metrics and replay consumers."""

import math
from dataclasses import dataclass
from enum import StrEnum

from robot_fleet.models.validation import identifier, integer, number

type EventValue = str | int | float | bool | None


class EventKind(StrEnum):
    TASK_CREATED = "TASK_CREATED"
    TASK_ASSIGNED = "TASK_ASSIGNED"
    TASK_STARTED = "TASK_STARTED"
    TASK_COMPLETED = "TASK_COMPLETED"
    TASK_REQUEUED = "TASK_REQUEUED"
    TASK_FAILED = "TASK_FAILED"
    ROBOT_STATE_CHANGED = "ROBOT_STATE_CHANGED"
    ROBOT_MOVED = "ROBOT_MOVED"
    ROUTE_PLANNED = "ROUTE_PLANNED"
    MOVEMENT_CONFLICT = "MOVEMENT_CONFLICT"
    COMMUNICATION_CHANGED = "COMMUNICATION_CHANGED"
    MESSAGE_SENT = "MESSAGE_SENT"
    MESSAGE_DELIVERED = "MESSAGE_DELIVERED"
    MESSAGE_DROPPED = "MESSAGE_DROPPED"
    MESSAGE_REJECTED = "MESSAGE_REJECTED"
    LINK_DOWN = "LINK_DOWN"
    LINK_RESTORED = "LINK_RESTORED"
    ROBOT_CONNECTED = "ROBOT_CONNECTED"
    ROBOT_DISCONNECTED = "ROBOT_DISCONNECTED"
    PEER_STATE_CHANGED = "PEER_STATE_CHANGED"
    OWNERSHIP_CHANGED = "OWNERSHIP_CHANGED"
    SIMULATION_STARTED = "SIMULATION_STARTED"
    SIMULATION_PAUSED = "SIMULATION_PAUSED"
    SIMULATION_COMPLETED = "SIMULATION_COMPLETED"
    AUCTION_STARTED = "AUCTION_STARTED"
    BID_SUBMITTED = "BID_SUBMITTED"
    BID_RECEIVED = "BID_RECEIVED"
    AUCTION_CLOSED = "AUCTION_CLOSED"
    TASK_AWARDED = "TASK_AWARDED"
    TASK_ACCEPTED = "TASK_ACCEPTED"
    TASK_RELEASED = "TASK_RELEASED"
    TASK_REALLOCATED = "TASK_REALLOCATED"
    MAINTENANCE_UNAVAILABLE = "MAINTENANCE_UNAVAILABLE"
    MAINTENANCE_REQUESTED = "MAINTENANCE_REQUESTED"
    MAINTENANCE_STARTED = "MAINTENANCE_STARTED"
    MAINTENANCE_COMPLETED = "MAINTENANCE_COMPLETED"
    ROBOT_FAILED = "ROBOT_FAILED"
    ROBOT_RESTORED = "ROBOT_RESTORED"
    REPLAN_FAILED = "REPLAN_FAILED"
    ROUTE_REPLANNED = "ROUTE_REPLANNED"
    ROUTE_UNREACHABLE = "ROUTE_UNREACHABLE"
    LEASE_RENEWED = "LEASE_RENEWED"
    LEASE_EXPIRED = "LEASE_EXPIRED"
    MOVE_INTENT_CREATED = "MOVE_INTENT_CREATED"
    MOVE_RESERVED = "MOVE_RESERVED"
    MOVE_REJECTED = "MOVE_REJECTED"
    ROBOT_WAIT_STARTED = "ROBOT_WAIT_STARTED"
    ROBOT_WAIT_ENDED = "ROBOT_WAIT_ENDED"
    WAIT_INTERVAL = "WAIT_INTERVAL"
    EDGE_SWAP_PREVENTED = "EDGE_SWAP_PREVENTED"
    DEADLOCK_DETECTED = "DEADLOCK_DETECTED"
    DEADLOCK_RESOLVED = "DEADLOCK_RESOLVED"
    ROBOT_YIELDED = "ROBOT_YIELDED"
    ROUTE_INVALIDATED = "ROUTE_INVALIDATED"
    STARVATION_PREVENTED = "STARVATION_PREVENTED"
    MOTION_BLOCKED = "MOTION_BLOCKED"
    CHARGER_SELECTED = "CHARGER_SELECTED"
    CHARGER_REQUESTED = "CHARGER_REQUESTED"
    CHARGER_RESERVED = "CHARGER_RESERVED"
    CHARGER_RELEASED = "CHARGER_RELEASED"
    CHARGING_STARTED = "CHARGING_STARTED"
    CHARGING_COMPLETED = "CHARGING_COMPLETED"
    CHARGING_INTERVAL = "CHARGING_INTERVAL"
    BATTERY_LOW = "BATTERY_LOW"
    BATTERY_CRITICAL = "BATTERY_CRITICAL"
    ENERGY_ROUTE_UNSAFE = "ENERGY_ROUTE_UNSAFE"
    ENERGY_FAILURE = "ENERGY_FAILURE"
    ENERGY_CONSUMED = "ENERGY_CONSUMED"
    OBSTACLE_ADDED = "OBSTACLE_ADDED"
    OBSTACLE_REMOVED = "OBSTACLE_REMOVED"
    ROBOT_REMOVED = "ROBOT_REMOVED"


# Per-copy counters are also available directly from the simulated transport.
TRAFFIC_COUNTER_EVENTS = frozenset(
    {
        EventKind.MESSAGE_SENT,
        EventKind.MESSAGE_DELIVERED,
        EventKind.MESSAGE_DROPPED,
    }
)


@dataclass(frozen=True, slots=True)
class DomainEvent:
    """Ordered per-run observation, with immutable scalar key/value details.

    The simulation journal assigns global sequence numbers. Transport streams use local counters.
    Events are observations, not an alternate reliable channel for peer/task discovery.
    """

    run_id: str
    sequence: int
    timestamp: float
    kind: EventKind
    robot_id: str | None = None
    task_id: str | None = None
    details: tuple[tuple[str, EventValue], ...] = ()

    def __post_init__(self) -> None:
        identifier("run_id", self.run_id)
        integer("sequence", self.sequence)
        number("timestamp", self.timestamp)
        if not isinstance(self.kind, EventKind):
            raise ValueError("kind must be an EventKind")
        for name, entity_id in (("robot_id", self.robot_id), ("task_id", self.task_id)):
            if entity_id is not None:
                identifier(name, entity_id)
        if not isinstance(self.details, tuple):
            raise ValueError("details must be an immutable tuple")
        keys: set[str] = set()
        for item in self.details:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError("details entries must be (key, scalar) tuples")
            key, value = item
            identifier("detail key", key)
            if key in keys:
                raise ValueError("detail keys must be unique")
            keys.add(key)
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError("event values must be JSON scalars")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("event values must be finite")
