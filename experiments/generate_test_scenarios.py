"""Rebuild the deterministic regression scenarios and their expected outcomes."""

import json
from pathlib import Path
from random import Random
from typing import Any

from robot_fleet.gui.scenario_catalog import EXPECTATIONS, REGRESSION_GROUPS

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "src/robot_fleet/gui/scenarios/regression"
# These placements leave enough passing room for the successful cases.
SEED_OVERRIDES = {("switchbacks", 3): 2043, ("switchbacks", 9): 2029, ("charging", 11): 2131}

type Cell = tuple[int, int]


def layout(family: str, width: int, height: int, variant: int) -> set[Cell]:
    """Keep the ordinary maps connected through open perimeter cells or corridor ends."""
    if family == "aisles":
        gap = height // 2
        return {(x, y) for x in range(3, width - 2, 3) for y in range(2, height - 2) if y != gap}
    if family == "crossings":
        mid_x, mid_y = width // 2, height // 2
        return {
            (x, y)
            for x in range(2, width - 2)
            for y in range(2, height - 2)
            if abs(x - mid_x) > 1 and abs(y - mid_y) > 1 and (x in (2, width - 3) or y % 2 == 0)
        }
    if family == "loops":
        return {(x, y) for x in range(3 + variant % 2, width - 3) for y in range(3, height - 3)}
    if family == "switchbacks":
        return {
            (x, y)
            for index, x in enumerate(range(4, width - 2, 4))
            for y in (range(height - 3) if (index + variant) % 2 else range(3, height))
        }
    return {
        (x, y)
        for start in range(4, width - 2, 4)
        for y in range(3, height - 2, 4)
        for x in (start, start + 1)
    }


def task(index: int, position: Cell, priority: int, duration: float) -> dict[str, Any]:
    return {
        "id": f"t{index:02d}",
        "position": position,
        "priority": priority,
        "service_duration": duration,
    }


def build(family: str, variant: int, seed: int) -> tuple[dict[str, Any], dict[str, Any]]:
    random = Random(seed)
    width = 12 + variant % 5 + int(family in {"aisles", "switchbacks"})
    height = 9 + (variant * 3 + seed // 100) % 5
    obstacles = layout(family, width, height, variant)
    low_battery = family == "charging"
    arrivals = family == "arrivals"
    recovery = family == "recovery"
    isolated = family == "limits" and variant <= 4
    lost = family == "limits" and 5 <= variant <= 8
    trapped = family == "limits" and variant >= 9

    if isolated:
        divider = 4 + variant
        obstacles.update((divider, y) for y in range(height))
    if trapped:
        obstacles.update({(0, 1), (1, 0)})

    bays = [(0, 0), (1, 0)] if low_battery and variant % 2 == 0 else [(0, 0)]
    slots = bays.copy()
    if not low_battery and not trapped:
        slots.append((width - 1, height - 1))
    stations = [
        {
            "station_id": "Док",
            "position": bays[0],
            "capacity": len(bays),
            "slots": bays,
            "charging_rate": 10 + variant % 3,
        }
    ]
    if len(slots) > len(bays):
        stations.append({"station_id": "Резерв", "position": slots[-1], "charging_rate": 10})

    forced = [(0, 1), (1, 1), (2, 0)] if low_battery else []
    if recovery:
        forced = [(1, 1)]
    if trapped:
        forced = [(0, 0)]
    first_job = (2, 1)
    unreachable = (width - 1, 1)

    pool = [
        (x, y)
        for y in range(height)
        for x in range(width)
        if (x, y) not in obstacles
        and (x, y) not in slots
        and (x, y) not in forced
        and (not recovery or (x, y) != first_job)
        and (not isolated or x < divider)
    ]
    random.shuffle(pool)
    robot_count = 4 + variant % 3 if low_battery or recovery else 3 + variant % 4
    positions = forced + pool[: robot_count - len(forced)]
    if trapped:
        positions = forced
    free = [p for p in pool if p not in positions]
    if recovery:
        # r1 begins next to the top-priority task. Place the remaining fleet farther away.
        positions = forced + [p for p in free if p[0] > 3][: robot_count - 1]
        free = [p for p in pool if p not in positions]
    robots = [
        {"id": f"r{i}", "position": pos, "battery": 100} for i, pos in enumerate(positions, 1)
    ]
    if low_battery or trapped:
        for robot, battery in zip(robots, (20, 23, 27), strict=False):
            robot["battery"] = battery + variant % 2

    task_count = 4 + variant % 5
    goals = free[:task_count]
    if recovery:
        goals = [first_job, *goals[:-1]]
    if isolated:
        goals[-1] = unreachable
    if trapped:
        goals = goals[:1]
    tasks = [
        task(
            i,
            pos,
            12 if recovery and i == 1 else 1 + (i + variant) % 4,
            5 if recovery and i == 1 else (1, 1.5, 2, 2.5)[(i + variant) % 4],
        )
        for i, pos in enumerate(goals, 1)
    ]
    events = []
    if arrivals:
        for offset in range(3):
            when = 6 + offset * 3 + variant % 3
            add = task(task_count + offset + 1, free[task_count + offset], 7 + offset, 2)
            events.append({"at": when, "kind": "TASK_ARRIVAL", "task": {**add, "created_at": when}})
    elif recovery:
        events.extend(
            (
                {"at": 2, "kind": "ROBOT_FAILURE", "robot_id": "r1"},
                {"at": 9 + variant % 3, "kind": "ROBOT_RESTORE", "robot_id": "r1"},
            )
        )

    name = REGRESSION_GROUPS[family]
    if isolated:
        name = "Ізольована зона"
    elif lost:
        name = "Втрата всіх повідомлень"
    elif trapped:
        name = "Заблокований вихід із дока"
    data = {
        "format_version": 1,
        "name": f"{name} · {variant:02d}",
        "grid": {
            "width": width,
            "height": height,
            "obstacles": sorted(obstacles),
            "chargers": slots,
        },
        "config": {
            "seed": seed,
            "tick_duration": 0.1,
            "robot_speed": 2 + variant % 2,
            "motion": {"enabled": True},
            "auction": {
                "bid_window": 0.5,
                "grant_timeout": 0.7,
                "retry_delay": 0.2,
                "lease_duration": 15,
                "renewal_margin": 3,
            },
        },
        "robots": robots,
        "tasks": tasks,
        "stations": stations,
    }
    if lost:
        data["config"]["communication"] = {"packet_loss": 1}
    if events:
        data["scheduled_events"] = events
    total = len(tasks) + (3 if arrivals else 0)
    expectation = {
        "path": f"{family}/{variant:02d}.json",
        "max_time": 30 if isolated or lost or trapped else 75,
        "status": "BLOCKED" if trapped else "TIME_LIMIT" if isolated or lost else "COMPLETED",
        "completed": 0 if lost or trapped else total - int(isolated),
        "total": total,
    }
    if low_battery:
        expectation["charges"] = 3
    if recovery:
        expectation["reassignments"] = 1
    return data, expectation


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    expectations = []
    for index, key in enumerate(REGRESSION_GROUPS):
        for variant in range(1, 12):
            seed = SEED_OVERRIDES.get((key, variant), 1700 + index * 100 + variant)
            data, expected = build(key, variant, seed)
            write_json(SCENARIOS / expected["path"], data)
            expectations.append(expected)
    write_json(EXPECTATIONS, expectations)


if __name__ == "__main__":
    main()
