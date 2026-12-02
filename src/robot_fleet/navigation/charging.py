"""Local charger/energy estimates and a non-strategic FIFO capacity ledger."""

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite

from robot_fleet.models import SimulationConfig, Task
from robot_fleet.models.motion import ChargingStation
from robot_fleet.models.validation import Cell, number
from robot_fleet.navigation import astar
from robot_fleet.navigation.grid import GridMap


@dataclass(frozen=True, slots=True)
class StationView:
    station: ChargingStation
    reservations: tuple[tuple[str, Cell], ...] = ()
    queue: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ChargerChoice:
    station_id: str
    slot: Cell
    distance: int
    cost: float


def travel_energy(distance: int, config: SimulationConfig) -> float:
    return distance * (
        config.energy.movement_per_cell + config.energy.idle_per_second / config.robot_speed
    )


def return_energy(
    grid: GridMap, start: Cell, stations: tuple[ChargingStation, ...], config: SimulationConfig
) -> float | None:
    distances = [
        len(path) - 1
        for station in stations
        for slot in station.slots
        if (path := astar(grid, start, slot)) is not None
    ]
    return travel_energy(min(distances), config) if distances else None


def task_energy_safe(
    grid: GridMap,
    start: Cell,
    battery: float,
    task: Task,
    stations: tuple[ChargingStation, ...],
    config: SimulationConfig,
    *,
    remaining_service: float | None = None,
) -> bool:
    number("battery", battery)
    path = astar(grid, start, task.position) if grid.is_walkable(task.position) else None
    back = return_energy(grid, task.position, stations, config) if path is not None else None
    if path is None or back is None:
        return False
    service = task.service_duration if remaining_service is None else remaining_service
    number("remaining_service", service)
    budget = (
        travel_energy(len(path) - 1, config)
        + back
        + config.energy.reserve_percent
        + service * (config.energy.working_per_second + config.energy.idle_per_second)
        + (config.auction.bid_window + config.auction.grant_timeout) * config.energy.idle_per_second
    )
    return isfinite(budget) and battery >= budget


def choose_charger(
    grid: GridMap,
    start: Cell,
    battery: float,
    views: tuple[StationView, ...],
    config: SimulationConfig,
    *,
    unavailable_slots: frozenset[Cell] = frozenset(),
) -> ChargerChoice | None:
    choices = []
    for view in views:
        reserved = {slot for _, slot in view.reservations}
        for slot in view.station.slots:
            path = astar(grid, start, slot)
            if path is None:
                continue
            distance = len(path) - 1
            if travel_energy(distance, config) > battery:
                continue
            cost = (
                distance
                + config.charging.occupancy_penalty * (slot in reserved)
                + config.charging.queue_penalty * len(view.queue)
            )
            choices.append(ChargerChoice(view.station.station_id, slot, distance, cost))
    return (
        min(
            choices,
            key=lambda choice: (
                choice.slot in unavailable_slots,
                choice.cost,
                choice.station_id,
                choice.slot,
            ),
        )
        if choices
        else None
    )


class ChargerLedger:
    """Agents select a station/slot; infrastructure only enforces physical capacity.

    FIFO request sequence then robot ID; no central charger destination selection.
    Failure/removal/cancellation releases claims, not the physical body occupying a slot.
    """

    def __init__(self, stations: tuple[ChargingStation, ...]) -> None:
        self.stations = {station.station_id: station for station in stations}
        self.requests: dict[str, tuple[str, Cell, int]] = {}
        self.reservations: dict[str, tuple[str, Cell]] = {}
        self._sequence = 0

    def request(self, robot_id: str, station_id: str, slot: Cell) -> bool:
        if slot not in self.stations[station_id].slots:
            raise ValueError("requested slot is not in station")
        existing = self.requests.get(robot_id)
        if existing is not None and existing[:2] == (station_id, slot):
            return False
        self.release(robot_id)
        self.requests[robot_id] = (station_id, slot, self._sequence)
        self._sequence += 1
        return True

    def release(self, robot_id: str) -> bool:
        existed = robot_id in self.requests or robot_id in self.reservations
        self.requests.pop(robot_id, None)
        self.reservations.pop(robot_id, None)
        return existed

    def allocate(self, positions: Mapping[str, Cell]) -> tuple[str, ...]:
        occupants = {position: robot for robot, position in positions.items()}
        held = {slot for _, slot in self.reservations.values()}
        granted = []
        for robot, (station_id, slot, _) in sorted(
            self.requests.items(), key=lambda item: (item[1][2], item[0])
        ):
            if robot in self.reservations or robot not in positions:
                continue
            if slot not in held and occupants.get(slot) in {None, robot}:
                self.reservations[robot] = (station_id, slot)
                held.add(slot)
                granted.append(robot)
        return tuple(granted)

    def views(self) -> tuple[StationView, ...]:
        return tuple(
            StationView(
                station,
                tuple(
                    sorted(
                        (robot, slot)
                        for robot, (name, slot) in self.reservations.items()
                        if name == station.station_id
                    )
                ),
                tuple(
                    robot
                    for robot, (name, _, _) in sorted(
                        self.requests.items(), key=lambda item: item[1][2]
                    )
                    if name == station.station_id and robot not in self.reservations
                ),
            )
            for station in sorted(self.stations.values(), key=lambda station: station.station_id)
        )
