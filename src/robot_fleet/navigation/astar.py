"""Deterministic A* for unit-cost, four-connected grids."""

from heapq import heappop, heappush
from itertools import count

from robot_fleet.models.validation import Cell
from robot_fleet.navigation.grid import GridMap


def manhattan(a: Cell, b: Cell) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def astar(
    grid: GridMap,
    start: Cell,
    goal: Cell,
    *,
    blocked: frozenset[Cell] = frozenset(),
) -> tuple[Cell, ...] | None:
    """Return a shortest path including both endpoints, or None if unreachable.

    Invalid/static-obstructed endpoints raise ValueError. Temporary occupancy can
    make either endpoint unreachable without making the request invalid. Paths
    have deterministic tie-breaking; no diagonal moves or wall corner cutting.
    A robot route is the returned path with the first cell removed.
    """
    grid.validate_cell(start, walkable=True)
    grid.validate_cell(goal, walkable=True)
    if not isinstance(blocked, frozenset):
        raise ValueError("blocked must be a frozenset")
    for position in blocked:
        grid.validate_cell(position)
    if start in blocked or goal in blocked:
        return None

    order = count()
    heuristic = manhattan(start, goal)
    frontier: list[tuple[int, int, int, int, Cell]] = [
        (heuristic, heuristic, next(order), 0, start)
    ]
    costs: dict[Cell, int] = {start: 0}
    parents: dict[Cell, Cell] = {}
    while frontier:
        _, _, _, cost, current = heappop(frontier)
        if cost != costs[current]:
            continue  # Stale entry superseded by a cheaper route.
        if current == goal:
            path = [current]
            while current != start:
                current = parents[current]
                path.append(current)
            return tuple(reversed(path))
        for neighbor in grid.neighbors(current):
            if neighbor in blocked:
                continue
            candidate = cost + 1
            if neighbor not in costs or candidate < costs[neighbor]:
                costs[neighbor] = candidate
                parents[neighbor] = current
                heuristic = manhattan(neighbor, goal)
                heappush(
                    frontier, (candidate + heuristic, heuristic, next(order), candidate, neighbor)
                )
    return None
