"""Reservation policy configuration and physical charger slots (no GUI dependencies)."""

from dataclasses import dataclass

from robot_fleet.models.validation import Cell, cell, identifier, integer, number


@dataclass(frozen=True, slots=True)
class MotionConfig:
    # Scenarios without a motion configuration retain independent movement.
    enabled: bool = False
    replan_after_wait_ticks: int = 10
    deadlock_after_ticks: int = 20
    blocked_after_ticks: int = 200
    aging_interval_ticks: int = 5
    yield_hold_ticks: int = 5
    max_substeps: int = 64

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ValueError("motion.enabled must be bool")
        for name in (
            "replan_after_wait_ticks",
            "deadlock_after_ticks",
            "blocked_after_ticks",
            "aging_interval_ticks",
            "yield_hold_ticks",
            "max_substeps",
        ):
            integer(name, getattr(self, name), minimum=1)
        if self.blocked_after_ticks <= self.deadlock_after_ticks:
            raise ValueError("blocked_after_ticks must exceed deadlock_after_ticks")


@dataclass(frozen=True, slots=True)
class ChargingConfig:
    enabled: bool = True
    minimum_bid_battery: float = 25.0
    charge_seek_threshold: float = 35.0
    critical_battery_threshold: float = 15.0
    resume_work_threshold: float = 80.0
    occupancy_penalty: float = 3.0
    queue_penalty: float = 2.0

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ValueError("charging.enabled must be bool")
        for name in (
            "minimum_bid_battery",
            "charge_seek_threshold",
            "critical_battery_threshold",
            "resume_work_threshold",
        ):
            number(name, getattr(self, name))
        if not (
            0
            <= self.critical_battery_threshold
            <= self.minimum_bid_battery
            <= self.charge_seek_threshold
            < self.resume_work_threshold
            <= 100
        ):
            raise ValueError("require critical <= minimum_bid <= seek < resume <= 100")
        number("occupancy_penalty", self.occupancy_penalty)
        number("queue_penalty", self.queue_penalty)


@dataclass(frozen=True, slots=True)
class ChargingStation:
    station_id: str
    position: Cell
    capacity: int = 1
    charging_rate: float = 5.0
    slots: tuple[Cell, ...] = ()

    def __post_init__(self) -> None:
        identifier("station_id", self.station_id)
        cell("station position", self.position)
        integer("station capacity", self.capacity, minimum=1)
        number("charging_rate", self.charging_rate, positive=True)
        if not isinstance(self.slots, tuple):
            raise ValueError("station slots must be immutable")
        if not self.slots:
            object.__setattr__(self, "slots", (self.position,))
        for slot in self.slots:
            cell("station slot", slot)
        if (
            len(self.slots) != self.capacity
            or len(set(self.slots)) != self.capacity
            or self.position not in self.slots
        ):
            raise ValueError("capacity requires distinct explicit slots including position")
