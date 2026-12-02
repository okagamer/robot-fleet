"""Strict JSON scenario I/O for clean initial conditions (not saved runtimes)."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from robot_fleet.models import (
    AuctionConfig,
    BidWeights,
    CommunicationConfig,
    CommunicationStatus,
    EnergyConfig,
    Robot,
    RobotState,
    SimulationConfig,
    Task,
    TaskState,
)
from robot_fleet.models.motion import ChargingConfig, ChargingStation, MotionConfig
from robot_fleet.models.validation import Cell, identifier, integer
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction


def _mapping(value: object, allowed: set[str], context: str) -> dict[str, Any]:
    # Any is confined to the JSON boundary; constructors validate scalar types.
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError(f"{context} must be an object with string keys")
    unknown = value.keys() - allowed
    if unknown:
        raise ValueError(f"unknown {context} fields: {sorted(unknown)}")
    return dict(value)


def _required(data: dict[str, Any], key: str, context: str) -> Any:
    if key not in data:
        raise ValueError(f"missing {context} field: {key}")
    return data[key]


def _cell(value: object) -> Cell:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("coordinates must be JSON arrays [x, y]")
    x, y = value
    integer("x", x)
    integer("y", y)
    return x, y


def _list(value: object, context: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{context} must be an array")
    return value


def _cells(value: object, context: str) -> frozenset[Cell]:
    positions = tuple(_cell(v) for v in _list(value, context))
    if len(positions) != len(set(positions)):
        raise ValueError(f"duplicate cells in {context}")
    return frozenset(positions)


def _config(value: object) -> SimulationConfig:
    data = _mapping(
        value,
        {
            "tick_duration",
            "speed",
            "seed",
            "robot_speed",
            "default_service_duration",
            "replan_after_ticks",
            "energy",
            "communication",
            "auction",
            "motion",
            "charging",
        },
        "config",
    )
    energy = EnergyConfig(
        **_mapping(
            data.pop("energy", {}),
            {
                "movement_per_cell",
                "working_per_second",
                "idle_per_second",
                "charging_per_second",
                "reserve_percent",
                "low_battery_percent",
                "restore_percent",
            },
            "energy",
        )
    )
    communication = CommunicationConfig(
        **_mapping(
            data.pop("communication", {}),
            {
                "latency",
                "jitter",
                "packet_loss",
                "radius",
                "mailbox_capacity",
            },
            "communication",
        )
    )
    auction_data = _mapping(
        data.pop("auction", {}),
        {
            "bid_window",
            "grant_timeout",
            "lease_duration",
            "renewal_margin",
            "retry_delay",
            "aging_interval",
            "weights",
        },
        "auction",
    )
    weights = BidWeights(
        **_mapping(
            auction_data.pop("weights", {}),
            {
                "distance",
                "energy",
                "workload",
            },
            "weights",
        )
    )
    auction = AuctionConfig(**auction_data, weights=weights)
    motion = MotionConfig(
        **_mapping(
            data.pop("motion", {}),
            {
                "enabled",
                "replan_after_wait_ticks",
                "deadlock_after_ticks",
                "blocked_after_ticks",
                "aging_interval_ticks",
                "yield_hold_ticks",
                "max_substeps",
            },
            "motion",
        )
    )
    charging = ChargingConfig(
        **_mapping(
            data.pop("charging", {}),
            {
                "enabled",
                "minimum_bid_battery",
                "charge_seek_threshold",
                "critical_battery_threshold",
                "resume_work_threshold",
                "occupancy_penalty",
                "queue_penalty",
            },
            "charging",
        )
    )
    return SimulationConfig(
        **data,
        energy=energy,
        communication=communication,
        auction=auction,
        motion=motion,
        charging=charging,
    )


def _task(value: object, config: SimulationConfig) -> Task:
    data = _mapping(value, {"id", "position", "priority", "service_duration", "created_at"}, "task")
    return Task(
        id=_required(data, "id", "task"),
        position=_cell(_required(data, "position", "task")),
        priority=data.get("priority", 1),
        service_duration=data.get("service_duration", config.default_service_duration),
        created_at=data.get("created_at", 0.0),
    )


def _action(value: object, config: SimulationConfig) -> ScheduledAction:
    data = _mapping(
        value, {"at", "kind", "robot_id", "peer_id", "task", "position"}, "scheduled event"
    )
    kind = _required(data, "kind", "scheduled event")
    if not isinstance(kind, str):
        raise ValueError("scheduled event kind must be a string")
    return ScheduledAction(
        at=_required(data, "at", "scheduled event"),
        kind=ActionKind(
            {"ADD_OBSTACLE": "OBSTACLE_ADD", "REMOVE_OBSTACLE": "OBSTACLE_REMOVE"}.get(
                kind,
                kind,
            )
        ),
        robot_id=data.get("robot_id"),
        peer_id=data.get("peer_id"),
        task=None if "task" not in data else _task(data["task"], config),
        position=None if "position" not in data else _cell(data["position"]),
    )


@dataclass(frozen=True, slots=True)
class Scenario:
    """Validated initial conditions with deterministic robot/task ID ordering.

    Robots may start on chargers. Task points cannot overlap chargers, robots or
    each other in initial scenarios. Dynamic recurring tasks are a later feature.
    Unreachable points are valid: they are useful navigation/failure fixtures.
    """

    name: str
    grid: GridMap
    config: SimulationConfig
    robots: tuple[Robot, ...] = ()
    tasks: tuple[Task, ...] = ()
    scheduled_events: tuple[ScheduledAction, ...] = ()
    stations: tuple[ChargingStation, ...] = ()

    def __post_init__(self) -> None:
        identifier("scenario name", self.name)
        if not isinstance(self.grid, GridMap) or not isinstance(self.config, SimulationConfig):
            raise ValueError("scenario requires GridMap and SimulationConfig")
        if self.grid.revision != 0:
            raise ValueError("initial scenarios require a revision-zero grid")
        if not isinstance(self.stations, tuple) or not all(
            isinstance(s, ChargingStation) for s in self.stations
        ):
            raise ValueError("stations must be immutable ChargingStation records")
        if len({s.station_id for s in self.stations}) != len(self.stations):
            raise ValueError("duplicate station IDs")
        slots = [slot for s in self.stations for slot in s.slots]
        if len(slots) != len(set(slots)) or any(slot not in self.grid.chargers for slot in slots):
            raise ValueError("station slots must be distinct grid charger cells")
        for name, records, record_type in (
            ("robots", self.robots, Robot),
            ("tasks", self.tasks, Task),
        ):
            if not isinstance(records, tuple) or not all(
                isinstance(r, record_type) for r in records
            ):
                raise ValueError(f"{name} must be a tuple of {record_type.__name__} records")
            if len({r.id for r in records}) != len(records):
                raise ValueError(f"duplicate IDs in {name}")
            if len({r.position for r in records}) != len(records):
                raise ValueError(f"overlapping positions in {name}")
            for record in records:
                self.grid.validate_cell(record.position, walkable=True)
        for robot in self.robots:
            if (
                robot.state != RobotState.IDLE
                or robot.route
                or robot.current_task is not None
                or robot.travelled_distance != 0
                or robot.communication_status != CommunicationStatus.CONNECTED
            ):
                raise ValueError("scenarios require fresh idle connected robots")
        occupied = {r.position for r in self.robots} | self.grid.chargers
        for task in self.tasks:
            if task.position in occupied:
                raise ValueError("task points cannot overlap robots or chargers")
            if (
                task.status != TaskState.WAITING
                or task.created_at != 0
                or task.updated_at is not None
                or task.attempt_count != 0
                or task.version != 0
            ):
                raise ValueError("scenarios require fresh waiting tasks created at time zero")
        if not isinstance(self.scheduled_events, tuple) or not all(
            isinstance(a, ScheduledAction) for a in self.scheduled_events
        ):
            raise ValueError("scheduled_events must be a tuple of ScheduledAction")
        robot_ids = {r.id for r in self.robots}
        task_ids = {t.id for t in self.tasks}
        for action in self.scheduled_events:
            if action.kind == ActionKind.MAINTENANCE and not (
                self.config.motion.enabled and self.config.charging.enabled and self.grid.chargers
            ):
                raise ValueError("Обслуговування потребує режиму резервування та зарядної станції.")
            for robot_id in (action.robot_id, action.peer_id):
                if robot_id is not None and robot_id not in robot_ids:
                    raise ValueError("scheduled event references unknown robot")
            if action.task is not None:
                if action.task.id in task_ids:
                    raise ValueError("duplicate scheduled task ID")
                task_ids.add(action.task.id)
                self.grid.validate_cell(action.task.position, walkable=True)
            if action.position is not None:
                self.grid.validate_cell(action.position)
                if action.position in self.grid.chargers:
                    raise ValueError("obstacle event cannot edit a charger")
        object.__setattr__(
            self, "scheduled_events", tuple(sorted(self.scheduled_events, key=lambda a: a.at))
        )
        object.__setattr__(self, "robots", tuple(sorted(self.robots, key=lambda r: r.id)))
        object.__setattr__(self, "tasks", tuple(sorted(self.tasks, key=lambda t: t.id)))

    @classmethod
    def from_dict(cls, value: object) -> "Scenario":
        root = _mapping(
            value,
            {
                "format_version",
                "name",
                "grid",
                "config",
                "robots",
                "tasks",
                "scheduled_events",
                "stations",
            },
            "scenario",
        )
        version = _required(root, "format_version", "scenario")
        integer("format_version", version, minimum=1)
        if version != 1:
            raise ValueError("unsupported scenario format_version")
        grid_data = _mapping(
            _required(root, "grid", "scenario"),
            {"width", "height", "obstacles", "chargers"},
            "grid",
        )
        grid = GridMap(
            width=_required(grid_data, "width", "grid"),
            height=_required(grid_data, "height", "grid"),
            obstacles=_cells(grid_data.get("obstacles", []), "obstacles"),
            chargers=_cells(grid_data.get("chargers", []), "chargers"),
        )
        config = _config(root.get("config", {}))
        robots = []
        for entry in _list(root.get("robots", []), "robots"):
            data = _mapping(entry, {"id", "position", "battery"}, "robot")
            robots.append(
                Robot(
                    id=_required(data, "id", "robot"),
                    position=_cell(_required(data, "position", "robot")),
                    battery=data.get("battery", 100.0),
                )
            )
        tasks = tuple(_task(entry, config) for entry in _list(root.get("tasks", []), "tasks"))
        actions = tuple(
            _action(entry, config)
            for entry in _list(root.get("scheduled_events", []), "scheduled_events")
        )
        stations = []
        for entry in _list(root.get("stations", []), "stations"):
            data = _mapping(
                entry, {"station_id", "position", "capacity", "charging_rate", "slots"}, "station"
            )
            stations.append(
                ChargingStation(
                    _required(data, "station_id", "station"),
                    _cell(_required(data, "position", "station")),
                    data.get("capacity", 1),
                    data.get("charging_rate", config.energy.charging_per_second),
                    tuple(_cell(slot) for slot in _list(data.get("slots", []), "station slots")),
                )
            )
        return cls(
            _required(root, "name", "scenario"),
            grid,
            config,
            tuple(robots),
            tasks,
            actions,
            tuple(stations),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a versioned JSON-compatible description, including all settings."""
        result: dict[str, Any] = {
            "format_version": 1,
            "name": self.name,
            "grid": {
                "width": self.grid.width,
                "height": self.grid.height,
                "obstacles": [list(p) for p in sorted(self.grid.obstacles)],
                "chargers": [list(p) for p in sorted(self.grid.chargers)],
            },
            "config": asdict(self.config),
            "robots": [
                {"id": r.id, "position": list(r.position), "battery": r.battery}
                for r in self.robots
            ],
            "tasks": [
                {
                    "id": t.id,
                    "position": list(t.position),
                    "priority": t.priority,
                    "created_at": t.created_at,
                    "service_duration": t.service_duration,
                }
                for t in self.tasks
            ],
        }
        if self.stations:
            result["stations"] = [
                {
                    "station_id": s.station_id,
                    "position": list(s.position),
                    "capacity": s.capacity,
                    "charging_rate": s.charging_rate,
                    "slots": [list(slot) for slot in s.slots],
                }
                for s in self.stations
            ]
        if self.scheduled_events:
            result["scheduled_events"] = []
            for action in self.scheduled_events:
                entry: dict[str, Any] = {"at": action.at, "kind": action.kind.value}
                for field in ("robot_id", "peer_id"):
                    if getattr(action, field) is not None:
                        entry[field] = getattr(action, field)
                if action.position is not None:
                    entry["position"] = list(action.position)
                if action.task is not None:
                    task = action.task
                    entry["task"] = {
                        "id": task.id,
                        "position": list(task.position),
                        "priority": task.priority,
                        "created_at": task.created_at,
                        "service_duration": task.service_duration,
                    }
                result["scheduled_events"].append(entry)
        return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number: {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_scenario(path: str | Path) -> Scenario:
    """Load JSON, rejecting duplicate keys, non-finite numbers and unknown fields."""
    value = json.loads(
        Path(path).read_text(encoding="utf-8"),
        parse_constant=_reject_constant,
        object_pairs_hook=_unique_object,
    )
    return Scenario.from_dict(value)


def save_scenario(scenario: Scenario, path: str | Path) -> None:
    """Write stable UTF-8 JSON. Parent directories must already exist."""
    Path(path).write_text(
        json.dumps(scenario.to_dict(), indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
