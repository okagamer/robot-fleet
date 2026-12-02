"""Reproducible link parameters derived from scenario configuration."""

from dataclasses import dataclass

from robot_fleet.models import CommunicationConfig
from robot_fleet.models.validation import integer, number


@dataclass(frozen=True, slots=True)
class FaultConfig:
    packet_loss_probability: float = 0.0
    min_latency: float = 0.0
    max_latency: float = 0.0
    communication_range: float | None = None
    random_seed: int = 0
    mailbox_capacity: int = 256
    pending_capacity: int = 10_000

    def __post_init__(self) -> None:
        for name in ("packet_loss_probability", "min_latency", "max_latency"):
            number(name, getattr(self, name))
        if self.packet_loss_probability > 1 or self.min_latency > self.max_latency:
            raise ValueError("require loss in [0, 1] and min_latency <= max_latency")
        if self.communication_range is not None:
            number("communication_range", self.communication_range)
        integer("random_seed", self.random_seed)
        integer("mailbox_capacity", self.mailbox_capacity, minimum=1)
        integer("pending_capacity", self.pending_capacity, minimum=1)

    @classmethod
    def from_communication(cls, config: CommunicationConfig, seed: int = 0) -> "FaultConfig":
        """Adapt existing latency ± jitter settings without changing their schema."""
        return cls(
            packet_loss_probability=config.packet_loss,
            min_latency=config.latency - config.jitter,
            max_latency=config.latency + config.jitter,
            communication_range=config.radius,
            random_seed=seed,
            mailbox_capacity=config.mailbox_capacity,
        )
