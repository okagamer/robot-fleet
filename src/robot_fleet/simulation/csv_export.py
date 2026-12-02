"""Publish a complete, reproducible collection of headless observations."""

import csv
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, fields
from pathlib import Path
from tempfile import TemporaryDirectory

from robot_fleet.models import RobotState
from robot_fleet.simulation.engine import SimulationEngine
from robot_fleet.simulation.export import write_json
from robot_fleet.simulation.metrics import MetricsSummary, RobotMetrics, TaskMetrics
from robot_fleet.simulation.scenarios import Scenario


@contextmanager
def output_directory(destination: Path) -> Iterator[Path]:
    """Stage the whole bundle on the same filesystem, including the statistical summary."""
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError(f"output must be a new or empty directory: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        staging = Path(temporary) / "results"
        staging.mkdir()
        yield staging
        staging.rename(destination)


class CsvTables:
    def __init__(self, directory: Path, files: ExitStack) -> None:
        def table(name: str, columns: list[str]) -> csv.DictWriter[str]:
            handle = files.enter_context((directory / name).open("w", encoding="utf-8", newline=""))
            writer = csv.DictWriter(handle, ["run_id", *columns])
            writer.writeheader()
            return writer

        self.metadata = directory / "metadata"
        self.metadata.mkdir()
        self.count = 0
        nested = {"robots", "tasks", "recoveries", "makespan"}
        self.scalars = [f.name for f in fields(MetricsSummary) if f.name not in nested]
        self.runs = table(
            "runs.csv",
            [
                "scenario",
                "condition",
                "seed",
                "horizon_seconds",
                "steps",
                "status",
                "tasks_planned",
                "tasks_censored",
                "tasks_not_arrived",
                "workload_completed",
                "workload_makespan_seconds",
                "last_completion_at",
                *self.scalars,
                "latency_seconds",
                "jitter_seconds",
                "packet_loss",
                "metadata_file",
            ],
        )
        self.tasks = table("tasks.csv", [f.name for f in fields(TaskMetrics)])
        self.robots = table(
            "robots.csv",
            [
                *(f.name for f in fields(RobotMetrics) if f.name != "state_seconds"),
                *(f"{s.value.lower()}_seconds" for s in RobotState),
            ],
        )

    def write(
        self,
        engine: SimulationEngine,
        metrics: MetricsSummary,
        *,
        status: str,
        condition: str,
        horizon: float,
        commands: list[dict[str, object]] | None = None,
    ) -> None:
        self.write_run(
            engine.scenario,
            metrics,
            run_id=engine.run_id,
            ticks=engine.clock.ticks,
            timing_warnings=engine.timing_warnings,
            status=status,
            condition=condition,
            horizon=horizon,
            commands=commands,
        )

    def write_run(
        self,
        scenario: Scenario,
        metrics: MetricsSummary,
        *,
        run_id: str,
        ticks: int,
        timing_warnings: tuple[str, ...],
        status: str,
        condition: str,
        horizon: float,
        commands: list[dict[str, object]] | None = None,
    ) -> None:
        planned_ids = {t.task_id for t in metrics.tasks}
        planned_ids.update(a.task.id for a in scenario.scheduled_events if a.task is not None)
        planned = len(planned_ids)
        complete = planned > 0 and metrics.completed == planned
        self.count += 1
        metadata = self.metadata / f"run-{self.count:04d}.json"
        write_json(
            metadata,
            {
                "run_id": run_id,
                "scenario": scenario.to_dict(),
                "commands": commands or [],
                "timing_warnings": timing_warnings,
                "recoveries": [asdict(r) for r in metrics.recoveries],
            },
        )
        self.runs.writerow(
            {
                "run_id": run_id,
                "scenario": scenario.name,
                "condition": condition,
                "seed": scenario.config.seed,
                "horizon_seconds": horizon,
                "steps": ticks,
                "status": status,
                "tasks_planned": planned,
                "tasks_not_arrived": planned - metrics.tasks_total,
                "tasks_censored": sum(t.censored for t in metrics.tasks),
                "workload_completed": int(complete),
                "workload_makespan_seconds": metrics.makespan if complete else None,
                "last_completion_at": metrics.makespan,
                **{k: getattr(metrics, k) for k in self.scalars},
                "latency_seconds": scenario.config.communication.latency,
                "jitter_seconds": scenario.config.communication.jitter,
                "packet_loss": scenario.config.communication.packet_loss,
                "metadata_file": f"metadata/{metadata.name}",
            }
        )
        for task in sorted(metrics.tasks, key=lambda t: t.task_id):
            self.tasks.writerow({"run_id": run_id, **asdict(task), "censored": int(task.censored)})
        for robot in sorted(metrics.robots, key=lambda r: r.robot_id):
            row = asdict(robot)
            del row["state_seconds"]
            self.robots.writerow(
                {
                    "run_id": run_id,
                    **row,
                    **{f"{s.value.lower()}_seconds": seconds for s, seconds in robot.state_seconds},
                }
            )


def export_observation(
    destination: Path,
    engine: SimulationEngine,
    metrics: MetricsSummary,
    *,
    status: str,
    condition: str,
    horizon: float,
    commands: list[dict[str, object]] | None = None,
) -> None:
    with output_directory(destination) as directory, ExitStack() as files:
        CsvTables(directory, files).write(
            engine,
            metrics,
            status=status,
            condition=condition,
            horizon=horizon,
            commands=commands,
        )
