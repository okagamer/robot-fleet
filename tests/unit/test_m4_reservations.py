from dataclasses import FrozenInstanceError, replace
from itertools import permutations, product

import pytest

from robot_fleet.models.motion import MotionConfig
from robot_fleet.navigation.grid import GridMap
from robot_fleet.navigation.reservations import (
    MovementIntent,
    Occupancy,
    RejectionReason,
    ReservationTable,
)


def move(robot, source, target, **kwargs):
    return MovementIntent(robot, source, target, 1, 0, 0, 0.1, 1, **kwargs)


def resolve(grid, positions, intents, **kwargs):
    occupancy = Occupancy(grid, positions)
    result = ReservationTable(MotionConfig(enabled=True)).resolve(
        occupancy,
        grid,
        intents,
        versions=dict.fromkeys(positions, 1),
        tick=1,
        timestamp=0.1,
        **kwargs,
    )
    occupancy.commit(result.accepted, grid)
    return occupancy, result


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_vertex_winner_is_stable_and_loser_does_not_move(order):
    grid = GridMap(3, 1)
    intents = {"a": move("a", (0, 0), (1, 0)), "b": move("b", (2, 0), (1, 0))}
    occupancy, result = resolve(grid, {"a": (0, 0), "b": (2, 0)}, tuple(intents[r] for r in order))
    assert occupancy.robot_position("a") == (1, 0) and occupancy.robot_position("b") == (2, 0)
    assert result.rejected[0].reason == RejectionReason.VERTEX


def test_swap_and_stationary_occupants_are_never_crossed():
    grid = GridMap(3, 1)
    _, result = resolve(
        grid, {"a": (0, 0), "b": (1, 0)}, (move("a", (0, 0), (1, 0)), move("b", (1, 0), (0, 0)))
    )
    assert not result.accepted and all(
        r.reason == RejectionReason.EDGE_SWAP for r in result.rejected
    )
    _, result = resolve(grid, {"a": (0, 0), "b": (1, 0)}, (move("a", (0, 0), (1, 0)),))
    assert not result.accepted and result.rejected[0].blocking_robot == "b"


def test_vacating_chain_commits_atomically():
    grid = GridMap(4, 1)
    positions = {r: (i, 0) for i, r in enumerate("abc")}
    intents = tuple(move(r, (i, 0), (i + 1, 0)) for i, r in enumerate("abc"))
    occupancy, result = resolve(grid, positions, intents)
    assert len(result.accepted) == 3 and occupancy.robot_position("a") == (1, 0)


def test_low_priority_aging_eventually_wins_feasible_contention():
    grid = GridMap(3, 1)
    high = replace(move("a", (0, 0), (1, 0)), task_priority=4)
    won = False
    for wait in range(50):
        low = replace(move("b", (2, 0), (1, 0)), wait_ticks=wait)
        _, result = resolve(grid, {"a": (0, 0), "b": (2, 0)}, (high, low))
        if result.accepted[0].robot_id == "b":
            assert result.aging_winners == ("b",)
            won = True
            break
    assert won


@pytest.mark.parametrize(
    "field,value",
    [("path_version", 2), ("tick", 0), ("timestamp", 0), ("substep", 2), ("map_revision", 2)],
)
def test_stale_intents_do_not_move(field, value):
    grid = GridMap(2, 1)
    occupancy, result = resolve(
        grid, {"a": (0, 0)}, (replace(move("a", (0, 0), (1, 0)), **{field: value}),)
    )
    assert (
        occupancy.robot_position("a") == (0, 0)
        and result.rejected[0].reason == RejectionReason.STALE
    )


def test_obstacles_and_charger_reservations_are_enforced():
    grid = GridMap(2, 1, frozenset({(1, 0)}))
    _, result = resolve(grid, {"a": (0, 0)}, (move("a", (0, 0), (1, 0)),))
    assert result.rejected[0].reason == RejectionReason.OBSTACLE
    _, result = resolve(
        GridMap(2, 1), {"a": (0, 0)}, (move("a", (0, 0), (1, 0)),), forbidden={(1, 0): "b"}
    )
    assert result.rejected[0].reason == RejectionReason.CHARGER_RESERVED


@pytest.mark.parametrize(
    "emergency,holding,priority,wait,winner",
    [
        (1, False, 0, 0, "b"),
        (0, True, 0, 0, "b"),
        (0, False, 1, 0, "b"),
        (0, False, 0, 1, "b"),
        (0, False, 0, 0, "a"),
    ],
)
def test_documented_priority_order(emergency, holding, priority, wait, winner):
    a = move("a", (0, 0), (1, 0))
    b = replace(
        move("b", (2, 0), (1, 0)),
        emergency=emergency,
        holding=holding,
        task_priority=priority,
        wait_ticks=wait,
    )
    _, result = resolve(GridMap(3, 1), {"a": (0, 0), "b": (2, 0)}, (a, b))
    assert result.accepted[0].robot_id == winner


def test_occupancy_queries_removal_and_immutable_views():
    grid = GridMap(2, 1)
    occupancy = Occupancy(grid, {"a": (0, 0)})
    assert occupancy.is_occupied((0, 0)) and occupancy.occupant((0, 0)) == "a"
    assert not occupancy.can_enter(grid, (0, 0)) and occupancy.can_enter(grid, (0, 0), "a")
    with pytest.raises(TypeError):
        occupancy.positions["b"] = (1, 0)
    occupancy.remove("a")
    assert occupancy.robot_position("a") is None and occupancy.can_enter(grid, (0, 0))
    with pytest.raises(ValueError):
        Occupancy(grid, {"a": (0, 0), "b": (0, 0)})
    with pytest.raises(FrozenInstanceError):
        move("a", (0, 0), (1, 0)).tick = 2


@pytest.mark.parametrize("seed", range(25))
def test_exhaustive_small_world_conflict_invariants(seed):
    grid = GridMap(2, 2)
    layouts = list(permutations(((0, 0), (1, 0), (0, 1), (1, 1)), 3))
    layout = layouts[seed % len(layouts)]
    positions = dict(zip("abc", layout, strict=True))
    for choices in product(*(grid.neighbors(pos) + (pos,) for pos in layout)):
        intents = tuple(
            move(r, positions[r], target)
            for r, target in zip("abc", choices, strict=True)
            if target != positions[r]
        )
        occupancy, result = resolve(grid, positions, intents)
        assert len(set(occupancy.positions.values())) == 3
        edges = {(i.source_cell, i.target_cell) for i in result.accepted}
        assert not any((target, source) in edges for source, target in edges)
        assert all(grid.is_walkable(pos) for pos in occupancy.positions.values())
