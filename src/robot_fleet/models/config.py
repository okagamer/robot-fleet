"""Serializable configuration; core dependencies are standard-library only."""

from dataclasses import dataclass, field

from robot_fleet.models.motion import ChargingConfig, MotionConfig
from robot_fleet.models.validation import integer, number


@dataclass(frozen=True, slots=True)
class EnergyConfig:
    """Battery-percent consumption/charge rates and safe operating thresholds."""

    movement_per_cell: float = 0.5
    working_per_second: float = 0.1
    idle_per_second: float = 0.01
    charging_per_second: float = 5.0
    reserve_percent: float = 15.0
    low_battery_percent: float = 25.0
    restore_percent: float = 50.0

    def __post_init__(self) -> None:
        for name in ("movement_per_cell", "working_per_second", "idle_per_second"):
            number(name, getattr(self, name))
        number("charging_per_second", self.charging_per_second, positive=True)
        for name in ("reserve_percent", "low_battery_percent", "restore_percent"):
            value = getattr(self, name)
            number(name, value)
            if value > 100:
                raise ValueError(f"{name} must be <= 100")
        if not self.reserve_percent < self.low_battery_percent <= self.restore_percent:
            raise ValueError("require reserve < low_battery <= restore")


@dataclass(frozen=True, slots=True)
class CommunicationConfig:
    """Link timing in seconds, cell-radius range and bounded endpoint capacity.

    A null radius means unlimited range; zero permits only co-located endpoints.
    """

    latency: float = 0.0
    jitter: float = 0.0
    packet_loss: float = 0.0
    radius: float | None = None
    mailbox_capacity: int = 256

    def __post_init__(self) -> None:
        for name in ("latency", "jitter", "packet_loss"):
            number(name, getattr(self, name))
        if self.jitter > self.latency:
            raise ValueError("jitter cannot exceed latency (negative delivery delays)")
        if self.packet_loss > 1:
            raise ValueError("packet_loss must be in [0, 1]")
        if self.radius is not None:
            number("radius", self.radius)
        integer("mailbox_capacity", self.mailbox_capacity, minimum=1)


@dataclass(frozen=True, slots=True)
class BidWeights:
    """Nonnegative weights for the explicit-unit distance/energy/workload bid formula."""

    distance: float = 1.0
    energy: float = 1.0
    workload: float = 1.0

    def __post_init__(self) -> None:
        for name in ("distance", "energy", "workload"):
            number(name, getattr(self, name))
        if self.distance + self.energy + self.workload == 0:
            raise ValueError("at least one bid weight must be positive")


@dataclass(frozen=True, slots=True)
class AuctionConfig:
    """Contract Net deadlines, finite leases, retries and creation-age priorities."""

    bid_window: float = 3.0
    grant_timeout: float = 3.0
    lease_duration: float = 15.0
    renewal_margin: float = 5.0
    retry_delay: float = 1.0
    aging_interval: float = 30.0
    weights: BidWeights = field(default_factory=BidWeights)

    def __post_init__(self) -> None:
        for name in (
            "bid_window",
            "grant_timeout",
            "lease_duration",
            "renewal_margin",
            "retry_delay",
            "aging_interval",
        ):
            number(name, getattr(self, name), positive=True)
        if self.lease_duration <= self.grant_timeout + self.renewal_margin:
            raise ValueError("lease_duration must exceed grant_timeout + renewal_margin")
        if not isinstance(self.weights, BidWeights):
            raise ValueError("weights must be BidWeights")


@dataclass(frozen=True, slots=True)
class SimulationConfig:
    """Run settings; speed changes wall pacing, never tick duration or deadlines."""

    tick_duration: float = 0.1
    speed: float = 1.0
    seed: int = 0
    robot_speed: float = 1.0
    default_service_duration: float = 5.0
    replan_after_ticks: int = 10
    energy: EnergyConfig = field(default_factory=EnergyConfig)
    communication: CommunicationConfig = field(default_factory=CommunicationConfig)
    auction: AuctionConfig = field(default_factory=AuctionConfig)
    motion: MotionConfig = field(default_factory=MotionConfig)
    charging: ChargingConfig = field(default_factory=ChargingConfig)

    def __post_init__(self) -> None:
        for name in ("tick_duration", "speed", "robot_speed", "default_service_duration"):
            number(name, getattr(self, name), positive=True)
        integer("seed", self.seed)
        integer("replan_after_ticks", self.replan_after_ticks, minimum=1)
        for name, expected in (
            ("energy", EnergyConfig),
            ("communication", CommunicationConfig),
            ("auction", AuctionConfig),
            ("motion", MotionConfig),
            ("charging", ChargingConfig),
        ):
            if not isinstance(getattr(self, name), expected):
                raise ValueError(f"{name} must be {expected.__name__}")
