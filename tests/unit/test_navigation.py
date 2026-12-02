from collections import deque
from dataclasses import FrozenInstanceError
from itertools import product
from random import Random

import pytest

from robot_fleet.navigation import GridMap, astar


@pytest.mark.parametrize(
    "fields",
    [
        {"width": 0},
        {"height": -1},
        {"width": True},
        {"height": 1.5},
        {"obstacles": {(1, 1)}},
        {"chargers": [(0, 0)]},
        {"obstacles": frozenset({(3, 0)})},
        {"chargers": frozenset({(0, 3)})},
        {"obstacles": frozenset({(1, 1)}), "chargers": frozenset({(1, 1)})},
        {"revision": -1},
    ],
)
def test_invalid_grid(fields):
    with pytest.raises(ValueError):
        GridMap(**({"width": 3, "height": 3} | fields))


def test_grid_neighbors_and_revisions():
    grid = GridMap(3, 3, chargers=frozenset({(0, 0)}))
    assert grid.neighbors((1, 1)) == ((2, 1), (1, 2), (0, 1), (1, 0))
    assert grid.neighbors((0, 0)) == ((1, 0), (0, 1))
    assert not grid.contains((3, 0))
    with pytest.raises(FrozenInstanceError):
        grid.width = 5
    revised = grid.add_obstacle((1, 1))
    assert revised.revision == 1
    assert grid.revision == 0
    assert (1, 1) not in grid.obstacles
    assert revised.add_obstacle((1, 1)) is revised
    removed = revised.remove_obstacle((1, 1))
    assert removed.revision == 2
    assert removed.obstacles == grid.obstacles
    assert removed.remove_obstacle((1, 1)) is removed
    with pytest.raises(ValueError, match="charger"):
        grid.add_obstacle((0, 0))


def test_astar_reference_path_and_same_endpoint():
    grid = GridMap(3, 3)
    expected = ((0, 0), (1, 0), (2, 0), (2, 1), (2, 2))
    for _ in range(10):
        assert astar(grid, (0, 0), (2, 2)) == expected
    assert astar(grid, (1, 1), (1, 1)) == ((1, 1),)


def test_astar_detour_unreachable_and_temporary_occupancy():
    grid = GridMap(4, 3, obstacles=frozenset({(1, 0), (1, 1)}))
    path = astar(grid, (0, 0), (3, 0))
    assert path is not None and len(path) - 1 == 7
    assert astar(grid.add_obstacle((1, 2)), (0, 0), (3, 0)) is None
    assert astar(grid, (0, 0), (3, 0), blocked=frozenset({(1, 2)})) is None
    assert astar(grid, (0, 0), (3, 0), blocked=frozenset({(0, 0)})) is None
    assert astar(grid, (0, 0), (3, 0), blocked=frozenset({(3, 0)})) is None
    assert grid.revision == 0


@pytest.mark.parametrize(
    "start,goal,blocked",
    [
        ((-1, 0), (2, 2), frozenset()),
        ((0, 0), (3, 0), frozenset()),
        ((1, 1), (2, 2), frozenset()),
        ((0, 0), (1, 1), frozenset()),
        ((0, 0), (2, 2), frozenset({(4, 0)})),
        ((0, 0), (2, 2), {(2, 1)}),
    ],
)
def test_astar_rejects_invalid_requests(start, goal, blocked):
    grid = GridMap(3, 3, obstacles=frozenset({(1, 1)}))
    with pytest.raises(ValueError):
        astar(grid, start, goal, blocked=blocked)


def bfs_distance(grid, start, goal, blocked=frozenset()):
    """Independent shortest-path oracle (does not use grid.neighbors or A*)."""
    queue = deque([(start, 0)])
    visited = {start}
    while queue:
        (x, y), distance = queue.popleft()
        if (x, y) == goal:
            return distance
        for dx, dy in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            neighbor = (x + dx, y + dy)
            if (
                0 <= neighbor[0] < grid.width
                and 0 <= neighbor[1] < grid.height
                and neighbor not in grid.obstacles
                and neighbor not in blocked
                and neighbor not in visited
            ):
                visited.add(neighbor)
                queue.append((neighbor, distance + 1))
    return None


def assert_shortest_path(grid, start, goal, blocked=frozenset()):
    path = astar(grid, start, goal, blocked=blocked)
    distance = bfs_distance(grid, start, goal, blocked)
    if distance is None:
        assert path is None
    else:
        assert path is not None
        assert path[0] == start and path[-1] == goal
        assert len(path) - 1 == distance
        assert len(path) == len(set(path))
        for a, b in zip(path, path[1:], strict=False):
            assert abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1
        assert not set(path) & (grid.obstacles | blocked)


def test_astar_matches_bfs_on_every_three_by_three_obstacle_map():
    cells = tuple(product(range(3), repeat=2))
    for mask in range(1 << len(cells)):
        obstacles = frozenset(p for i, p in enumerate(cells) if mask & (1 << i))
        grid = GridMap(3, 3, obstacles)
        free = tuple(p for p in cells if p not in obstacles)
        for start, goal in product(free, repeat=2):
            assert_shortest_path(grid, start, goal)


@pytest.mark.parametrize("seed", range(20))
def test_astar_matches_bfs_on_seeded_maps(seed):
    rng = Random(seed)
    start, goal = (0, 0), (19, 14)
    cells = tuple(product(range(20), range(15)))
    obstacles = frozenset(p for p in cells if p not in {start, goal} and rng.random() < 0.25)
    blocked = frozenset(
        p for p in cells if p not in obstacles | {start, goal} and rng.random() < 0.05
    )
    assert_shortest_path(GridMap(20, 15, obstacles), start, goal, blocked)
