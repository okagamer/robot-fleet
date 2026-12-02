"""JSON projection of one snapshot for the read-only suite monitor."""

from dataclasses import asdict
from typing import Any

from robot_fleet.models import CommunicationStatus, Robot, RobotState, Task, TaskState
from robot_fleet.models.motion import ChargingStation
from robot_fleet.models.validation import Cell
from robot_fleet.navigation.charging import StationView
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.engine import SimulationSnapshot


def encode_map(snapshot: SimulationSnapshot) -> dict[str, Any]:
    grid = snapshot.grid
    return {
        "run_id": snapshot.run_id,
        "ticks": snapshot.ticks,
        "time": snapshot.time,
        "running": snapshot.running,
        "collision_safe": snapshot.collision_safe,
        "grid": {
            "width": grid.width,
            "height": grid.height,
            "obstacles": sorted(grid.obstacles),
            "chargers": sorted(grid.chargers),
            "revision": grid.revision,
        },
        "robots": [asdict(robot) for robot in snapshot.robots],
        "tasks": [asdict(task) for task in snapshot.tasks],
        "occupancy": snapshot.occupancy,
        "stations": [asdict(view.station) for view in snapshot.stations],
    }


def _cell(values: list[int]) -> Cell:
    x, y = values
    return x, y


def decode_map(data: dict[str, Any]) -> SimulationSnapshot:
    grid = data["grid"]
    return SimulationSnapshot(
        run_id=data["run_id"],
        ticks=data["ticks"],
        time=data["time"],
        running=data["running"],
        grid=GridMap(
            grid["width"],
            grid["height"],
            frozenset(map(_cell, grid["obstacles"])),
            frozenset(map(_cell, grid["chargers"])),
            grid["revision"],
        ),
        robots=tuple(
            Robot(
                **{
                    **row,
                    "position": _cell(row["position"]),
                    "route": tuple(map(_cell, row["route"])),
                    "velocity": tuple(row["velocity"]),
                    "state": RobotState(row["state"]),
                    "communication_status": CommunicationStatus(row["communication_status"]),
                }
            )
            for row in data["robots"]
        ),
        tasks=tuple(
            Task(**{**row, "position": _cell(row["position"]), "status": TaskState(row["status"])})
            for row in data["tasks"]
        ),
        agents=(),
        collision_safe=data["collision_safe"],
        occupancy=tuple((key, _cell(position)) for key, position in data["occupancy"]),
        stations=tuple(
            StationView(
                ChargingStation(
                    **{
                        **row,
                        "position": _cell(row["position"]),
                        "slots": tuple(map(_cell, row["slots"])),
                    }
                )
            )
            for row in data["stations"]
        ),
    )
