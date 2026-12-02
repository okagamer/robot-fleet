"""Immutable four-connected obstacle grid with revisioned map updates."""

from dataclasses import dataclass, replace

from robot_fleet.models.validation import Cell, cell, integer


@dataclass(frozen=True, slots=True)
class GridMap:
    """Grid coordinates have origin (0, 0), x rightward and y downward.

    Charger cells must be walkable. Temporary robot occupancy is supplied to the
    planner separately; it is not persisted as a static obstacle.
    """

    width: int
    height: int
    obstacles: frozenset[Cell] = frozenset()
    chargers: frozenset[Cell] = frozenset()
    revision: int = 0

    def __post_init__(self) -> None:
        integer("width", self.width, minimum=1)
        integer("height", self.height, minimum=1)
        integer("revision", self.revision)
        for name, cells in (("obstacles", self.obstacles), ("chargers", self.chargers)):
            if not isinstance(cells, frozenset):
                raise ValueError(f"{name} must be a frozenset")
            for position in cells:
                self.validate_cell(position)
        if self.obstacles & self.chargers:
            raise ValueError("chargers cannot overlap obstacles")

    def contains(self, position: Cell) -> bool:
        cell("position", position)
        return 0 <= position[0] < self.width and 0 <= position[1] < self.height

    def validate_cell(self, position: Cell, *, walkable: bool = False) -> None:
        if not self.contains(position):
            raise ValueError(f"cell {position} is outside the grid")
        if walkable and position in self.obstacles:
            raise ValueError(f"cell {position} is obstructed")

    def is_walkable(self, position: Cell) -> bool:
        return self.contains(position) and position not in self.obstacles

    def neighbors(self, position: Cell) -> tuple[Cell, ...]:
        """Return walkable neighbors in stable east, south, west, north order."""
        self.validate_cell(position, walkable=True)
        x, y = position
        candidates = ((x + 1, y), (x, y + 1), (x - 1, y), (x, y - 1))
        return tuple(
            p
            for p in candidates
            if 0 <= p[0] < self.width and 0 <= p[1] < self.height and p not in self.obstacles
        )

    def add_obstacle(self, position: Cell) -> "GridMap":
        """Return a revised map. Live robot/task placement is validated by the caller."""
        self.validate_cell(position)
        if position in self.chargers:
            raise ValueError("cannot obstruct a charger")
        if position in self.obstacles:
            return self
        return replace(self, obstacles=self.obstacles | {position}, revision=self.revision + 1)

    def remove_obstacle(self, position: Cell) -> "GridMap":
        self.validate_cell(position)
        if position not in self.obstacles:
            return self
        return replace(self, obstacles=self.obstacles - {position}, revision=self.revision + 1)
