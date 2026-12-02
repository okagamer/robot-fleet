"""Persistent wait-for graph observation, not route planning or task allocation."""

from collections.abc import Mapping
from dataclasses import dataclass

from robot_fleet.models.validation import integer


@dataclass(frozen=True, slots=True)
class DeadlockUpdate:
    detected: tuple[tuple[str, ...], ...]
    resolved: tuple[tuple[str, ...], ...]
    recovery: tuple[tuple[str, ...], ...]


class DeadlockDetector:
    def __init__(self, threshold: int) -> None:
        integer("deadlock threshold", threshold, minimum=1)
        self.threshold = threshold
        self._ages: dict[tuple[str, ...], int] = {}
        self._reported: set[tuple[str, ...]] = set()
        self._last_tick = -1

    @staticmethod
    def cycles(edges: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
        result: set[tuple[str, ...]] = set()
        for origin in sorted(edges):
            path: list[str] = []
            current = origin
            while current in edges and current not in path:
                path.append(current)
                current = edges[current]
            if current in path:
                result.add(tuple(sorted(path[path.index(current) :])))
        return tuple(sorted(result))

    def update(
        self, tick: int, edges: Mapping[str, str], passive: frozenset[str] = frozenset()
    ) -> DeadlockUpdate:
        integer("tick", tick)
        if tick <= self._last_tick:
            raise ValueError("deadlock observation requires a new tick")
        self._last_tick = tick
        groups = set(self.cycles(edges))
        # A stationary idle blocker cannot make a cycle but can still need to yield.
        groups.update(
            tuple(sorted((waiter, blocker)))
            for waiter, blocker in edges.items()
            if blocker in passive and waiter != blocker
        )
        resolved = tuple(sorted(self._reported - groups))
        self._reported.intersection_update(groups)
        self._ages = {group: self._ages.get(group, 0) + 1 for group in groups}
        detected = tuple(
            sorted(
                group
                for group, age in self._ages.items()
                if age >= self.threshold and group not in self._reported
            )
        )
        self._reported.update(detected)
        recovery = tuple(
            sorted(
                group
                for group, age in self._ages.items()
                if age >= self.threshold and age % self.threshold == 0
            )
        )
        return DeadlockUpdate(detected, resolved, recovery)
