"""Paired fixed-window experiments on a shared workload."""

import csv
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import replace
from enum import StrEnum
from fractions import Fraction
from pathlib import Path
from statistics import fmean, stdev

from robot_fleet.models.validation import integer, number
from robot_fleet.simulation.csv_export import CsvTables, output_directory
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenarios import Scenario


class Condition(StrEnum):
    BASELINE = "baseline"
    LATENCY = "latency"
    LOSS = "loss"
    FAILURE = "failure"


def _variant(
    scenario: Scenario,
    condition: Condition,
    seed: int,
    failure_at: float | None,
    failure_robot: str | None,
) -> Scenario:
    config = scenario.config
    comm = config.communication
    schedule = scenario.scheduled_events
    if condition == Condition.LATENCY:
        comm = replace(comm, latency=0.5, jitter=0.1)
    elif condition == Condition.LOSS:
        comm = replace(comm, packet_loss=0.2)
    elif condition == Condition.FAILURE:
        assert failure_at is not None and failure_robot is not None
        schedule += (ScheduledAction(failure_at, ActionKind.ROBOT_FAILURE, failure_robot),)
    return replace(
        scenario, config=replace(config, seed=seed, communication=comm), scheduled_events=schedule
    )


async def experiment(
    scenario: Scenario,
    destination: Path,
    *,
    conditions: list[Condition],
    seeds: list[int],
    horizon: float,
    max_steps: int,
    failure_at: float | None,
    failure_robot: str | None,
) -> None:
    number("horizon", horizon, positive=True)
    integer("max_steps", max_steps, minimum=1)
    ticks = Fraction(str(horizon)) / Fraction(str(scenario.config.tick_duration))
    if ticks.denominator != 1 or ticks > max_steps:
        raise ValueError("horizon must be a whole number of ticks within --max-steps")
    if not conditions or len(conditions) != len(set(conditions)):
        raise ValueError("conditions must be nonempty and unique")
    if not seeds or len(seeds) != len(set(seeds)):
        raise ValueError("seeds must be nonempty and unique")
    for seed in seeds:
        integer("seed", seed)
    if Condition.FAILURE in conditions:
        if failure_robot not in {r.id for r in scenario.robots} or failure_at is None:
            raise ValueError("failure condition requires --failure-at and a known --failure-robot")
        number("failure time", failure_at)
        if failure_at > horizon:
            raise ValueError("failure time exceeds observation horizon")
    elif failure_at is not None or failure_robot is not None:
        raise ValueError("failure options require the failure condition")

    with output_directory(destination) as directory:
        with ExitStack() as files:
            tables = CsvTables(directory, files)
            for seed in seeds:
                for condition in conditions:
                    variant = _variant(scenario, condition, seed, failure_at, failure_robot)
                    async with SimulationEngine(
                        variant, run_id=f"{condition}-{seed}", record_traffic=False
                    ) as engine:
                        engine.start()
                        for _ in range(int(ticks)):
                            await engine.step()
                        engine.pause()
                        tables.write(
                            engine,
                            engine.metrics(),
                            condition=condition,
                            horizon=horizon,
                            status=engine.outcome or RunStatus.TIME_LIMIT,
                        )
        _summarize(directory)


def _summarize(directory: Path) -> None:
    measures = (
        "workload_makespan_seconds",
        "average_waiting_time",
        "fleet_utilization",
        "total_distance",
        "replans",
        "movement_conflicts",
    )
    groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    with (directory / "runs.csv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            groups[row["condition"]].append(row)
    with (directory / "summary.csv").open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(
            out,
            [
                "condition",
                "runs",
                "completed_workloads",
                "tasks_observed",
                "tasks_completed",
                "tasks_failed",
                "tasks_censored",
                "tasks_not_arrived",
                "task_completion_rate",
                *(f"{metric}_{stat}" for metric in measures for stat in ("n", "mean", "sd")),
            ],
        )
        writer.writeheader()
        for condition, rows in groups.items():
            totals = {
                key: sum(int(row[key]) for row in rows)
                for key in (
                    "tasks_total",
                    "completed",
                    "workload_completed",
                    "failed_tasks",
                    "tasks_censored",
                    "tasks_not_arrived",
                )
            }
            observed, completed = totals["tasks_total"], totals["completed"]
            summary: dict[str, object] = {
                "condition": condition,
                "runs": len(rows),
                "completed_workloads": totals["workload_completed"],
                "tasks_observed": observed,
                "tasks_completed": completed,
                "tasks_failed": totals["failed_tasks"],
                "tasks_censored": totals["tasks_censored"],
                "tasks_not_arrived": totals["tasks_not_arrived"],
                "task_completion_rate": completed / observed if observed else None,
            }
            for metric in measures:
                values = [float(row[metric]) for row in rows if row[metric] != ""]
                summary[f"{metric}_n"] = len(values)
                summary[f"{metric}_mean"] = fmean(values) if values else None
                summary[f"{metric}_sd"] = stdev(values) if len(values) >= 2 else None
            writer.writerow(summary)
