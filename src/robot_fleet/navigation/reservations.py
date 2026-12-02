"""Deterministic one-cell microstep arbitration; never selects tasks or routes."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from robot_fleet.models.motion import MotionConfig
from robot_fleet.models.validation import Cell, cell, identifier, integer, number
from robot_fleet.navigation.astar import manhattan
from robot_fleet.navigation.grid import GridMap


class Occupancy:
    """Single physical position authority, with O(1) cell/robot lookups."""

    def __init__(self, grid: GridMap, positions: Mapping[str, Cell]) -> None:
        self._positions = dict(positions)
        self._cells = {position: robot for robot, position in positions.items()}
        if len(self._cells) != len(self._positions):
            raise ValueError("physical occupancy overlaps")
        for robot, position in self._positions.items():
            identifier("robot_id", robot)
            grid.validate_cell(position, walkable=True)

    @property
    def positions(self) -> Mapping[str, Cell]:
        return MappingProxyType(self._positions)

    def occupant(self, position: Cell) -> str | None:
        cell("position", position)
        return self._cells.get(position)

    def is_occupied(self, position: Cell) -> bool:
        return self.occupant(position) is not None

    def can_enter(self, grid: GridMap, position: Cell, robot_id: str | None = None) -> bool:
        return grid.is_walkable(position) and self.occupant(position) in {None, robot_id}

    def robot_position(self, robot_id: str) -> Cell | None:
        return self._positions.get(robot_id)

    def remove(self, robot_id: str) -> None:
        position = self._positions.pop(robot_id)
        del self._cells[position]

    def commit(self, moves: tuple["MovementIntent", ...], grid: GridMap) -> None:
        positions = dict(self._positions)
        for intent in moves:
            if positions.get(intent.robot_id) != intent.source_cell:
                raise ValueError("stale physical source")
            grid.validate_cell(intent.target_cell, walkable=True)
            positions[intent.robot_id] = intent.target_cell
        if len(set(positions.values())) != len(positions):
            raise ValueError("vertex collision in physical commit")
        edges = {(move.source_cell, move.target_cell) for move in moves}
        if any((target, source) in edges for source, target in edges):
            raise ValueError("edge swap in physical commit")
        self._positions = positions
        self._cells = {position: robot for robot, position in positions.items()}


@dataclass(frozen=True, slots=True)
class MovementIntent:
    robot_id: str
    source_cell: Cell
    target_cell: Cell
    path_version: int
    task_priority: int
    wait_ticks: int
    timestamp: float
    tick: int
    substep: int = 0
    emergency: int = 0
    holding: bool = False
    map_revision: int = 0

    def __post_init__(self) -> None:
        identifier("robot_id", self.robot_id)
        cell("source_cell", self.source_cell)
        cell("target_cell", self.target_cell)
        if manhattan(self.source_cell, self.target_cell) != 1:
            raise ValueError("intent must be a four-connected cell move")
        for name in (
            "path_version",
            "task_priority",
            "wait_ticks",
            "tick",
            "substep",
            "emergency",
            "map_revision",
        ):
            integer(name, getattr(self, name))
        number("timestamp", self.timestamp)
        if not isinstance(self.holding, bool):
            raise ValueError("holding must be bool")

    def priority_key(self, config: MotionConfig) -> tuple[int, int, int, int, str]:
        return (
            -self.emergency,
            -int(self.holding),
            -(self.task_priority + self.wait_ticks // config.aging_interval_ticks),
            -self.wait_ticks,
            self.robot_id,
        )


class RejectionReason(StrEnum):
    STALE = "STALE"
    OBSTACLE = "OBSTACLE"
    VERTEX = "VERTEX"
    EDGE_SWAP = "EDGE_SWAP"
    OCCUPIED = "OCCUPIED"
    CHARGER_RESERVED = "CHARGER_RESERVED"
    UNAUTHORIZED = "UNAUTHORIZED"


@dataclass(frozen=True, slots=True)
class MoveRejection:
    intent: MovementIntent
    reason: RejectionReason
    blocking_robot: str | None = None


@dataclass(frozen=True, slots=True)
class ReservationResult:
    accepted: tuple[MovementIntent, ...]
    rejected: tuple[MoveRejection, ...]
    aging_winners: tuple[str, ...] = ()


class ReservationTable:
    """Target/edge reservations live for one atomic physical microstep only.

    Following chains into a vacated cell are allowed. Stationary occupants and
    cycles (including swaps) are never pushed or teleported out of their cells.
    """

    def __init__(self, config: MotionConfig) -> None:
        self.config = config
        self.reservations: tuple[MovementIntent, ...] = ()

    def resolve(
        self,
        occupancy: Occupancy,
        grid: GridMap,
        intents: tuple[MovementIntent, ...],
        *,
        versions: Mapping[str, int],
        tick: int,
        timestamp: float,
        substep: int = 0,
        forbidden: Mapping[Cell, str] | None = None,
    ) -> ReservationResult:
        rejected: dict[str, MoveRejection] = {}
        candidates: dict[str, MovementIntent] = {}
        targets: dict[Cell, list[MovementIntent]] = defaultdict(list)
        aging: list[str] = []
        for intent in sorted(intents, key=lambda item: item.robot_id):
            if intent.robot_id in candidates or intent.robot_id in rejected:
                raise ValueError("duplicate robot intent")
            if (
                occupancy.robot_position(intent.robot_id) != intent.source_cell
                or versions.get(intent.robot_id) != intent.path_version
                or intent.tick != tick
                or intent.timestamp != timestamp
                or intent.substep != substep
                or intent.map_revision != grid.revision
            ):
                rejected[intent.robot_id] = MoveRejection(intent, RejectionReason.STALE)
            elif not grid.is_walkable(intent.target_cell):
                rejected[intent.robot_id] = MoveRejection(intent, RejectionReason.OBSTACLE)
            elif forbidden is not None and forbidden.get(intent.target_cell) not in {
                None,
                intent.robot_id,
            }:
                rejected[intent.robot_id] = MoveRejection(
                    intent, RejectionReason.CHARGER_RESERVED, forbidden[intent.target_cell]
                )
            else:
                candidates[intent.robot_id] = intent
                targets[intent.target_cell].append(intent)
        winners: dict[str, MovementIntent] = {}
        for group in targets.values():
            group.sort(key=lambda item: item.priority_key(self.config))
            winner = group[0]
            winners[winner.robot_id] = winner
            base = min(
                group,
                key=lambda item: (
                    -item.emergency,
                    -int(item.holding),
                    -item.task_priority,
                    item.robot_id,
                ),
            )
            if base.robot_id != winner.robot_id:
                aging.append(winner.robot_id)
            for loser in group[1:]:
                rejected[loser.robot_id] = MoveRejection(
                    loser, RejectionReason.VERTEX, winner.robot_id
                )
        allowed: dict[str, bool] = {}

        def permits(robot_id: str, visiting: frozenset[str]) -> bool:
            if robot_id in allowed:
                return allowed[robot_id]
            if robot_id in visiting:
                return False
            intent = winners[robot_id]
            blocker = occupancy.occupant(intent.target_cell)
            if blocker is None:
                result = True
            elif blocker not in winners:
                result = False
            else:
                other = winners[blocker]
                if other.target_cell == intent.source_cell:
                    rejected[robot_id] = MoveRejection(intent, RejectionReason.EDGE_SWAP, blocker)
                    result = False
                else:
                    result = permits(blocker, visiting | {robot_id})
            allowed[robot_id] = result
            if not result and robot_id not in rejected:
                rejected[robot_id] = MoveRejection(intent, RejectionReason.OCCUPIED, blocker)
            return result

        for robot_id in sorted(winners):
            permits(robot_id, frozenset())
        self.reservations = tuple(winners[robot] for robot in sorted(winners) if allowed[robot])
        return ReservationResult(
            self.reservations, tuple(rejected[r] for r in sorted(rejected)), tuple(sorted(aging))
        )
