"""Immutable presentation frames; no Qt or actor references cross the boundary."""

from dataclasses import dataclass
from enum import StrEnum

from robot_fleet.analytics.evidence import Evidence
from robot_fleet.models.events import DomainEvent
from robot_fleet.simulation.engine import RunStatus, SimulationSnapshot
from robot_fleet.simulation.metrics import MetricsSummary


class GuiState(StrEnum):
    NO_SCENARIO = "NO_SCENARIO"
    READY = "READY"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    BLOCKED = "BLOCKED"
    ERROR = "ERROR"


@dataclass(frozen=True, slots=True)
class Frame:
    sequence: int
    state: GuiState
    scenario_name: str | None
    snapshot: SimulationSnapshot | None
    metrics: MetricsSummary | None
    events: tuple[DomainEvent, ...] = ()
    speed: float = 1.0
    outcome: RunStatus | None = None
    omitted_events: int = 0
    warnings: tuple[str, ...] = ()
    maintenance_available: bool = False
    quorum_size: int = 0
    analytics: Evidence | None = None


@dataclass(frozen=True, slots=True)
class Failure:
    message: str
    traceback: str
    fatal: bool = False
