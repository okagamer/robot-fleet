"""Run the bundled scenario library independently of the desktop simulation."""

import asyncio
import json
import signal
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any

from robot_fleet.gui.scenario_catalog import (
    DEMONSTRATION_GROUPS,
    EXPECTATIONS,
    LIBRARY,
    REGRESSION_GROUPS,
    scenario_entries,
)
from robot_fleet.models import TaskState
from robot_fleet.models.validation import integer
from robot_fleet.simulation.csv_export import CsvTables, output_directory
from robot_fleet.simulation.engine import RunResult, RunStatus, SimulationEngine, SimulationSnapshot
from robot_fleet.simulation.export import write_json
from robot_fleet.simulation.inputs import ActionKind
from robot_fleet.simulation.scenarios import Scenario
from robot_fleet.simulation.suite_watch import encode_map


@dataclass(frozen=True, slots=True)
class SuiteCase:
    path: str
    group: str
    scenario: Scenario
    horizon: float
    expected_status: RunStatus
    expected_completed: int
    expected_total: int
    expected_charges: int | None = None
    expected_reassignments: int | None = None

    @property
    def planned_tasks(self) -> int:
        return len(self.scenario.tasks) + sum(
            event.kind == ActionKind.TASK_ARRIVAL for event in self.scenario.scheduled_events
        )


@dataclass(frozen=True, slots=True)
class SuiteRun:
    case: SuiteCase
    result: RunResult | None
    differences: tuple[str, ...]
    run_id: str | None = None

    @property
    def status(self) -> str:
        return self.result.status if self.result is not None else "ERROR"

    @property
    def matched(self) -> bool:
        return not self.differences

    def to_dict(self) -> dict[str, Any]:
        c = self.case
        m = self.result.metrics if self.result else None
        return {
            "path": c.path,
            "group": c.group,
            "scenario": c.scenario.name,
            "seed": c.scenario.config.seed,
            "robots": len(c.scenario.robots),
            "run_id": self.run_id,
            "status": self.status,
            "matches_expectations": self.matched,
            "differences": self.differences,
            "expected_status": c.expected_status,
            "expected_completed": c.expected_completed,
            "expected_charges": c.expected_charges,
            "expected_reassignments": c.expected_reassignments,
            "planned_tasks": c.planned_tasks,
            "expected_tasks": c.expected_total,
            "max_sim_time": c.horizon,
            "elapsed": m.elapsed if m else None,
            "completed": m.completed if m else None,
            "tasks_arrived": m.tasks_total if m else None,
            "charging_sessions": m.charging_sessions if m else None,
            "reassignments": m.reassignments if m else None,
            "movement_conflicts": m.movement_conflicts if m else None,
        }


def _cases(selection: str) -> tuple[SuiteCase, ...]:
    cases = []
    for group, title in DEMONSTRATION_GROUPS.items():
        if selection not in {"all", "demonstrations", group}:
            continue
        for path, scenario in scenario_entries(LIBRARY / group):
            count = len(scenario.tasks) + sum(
                e.kind == ActionKind.TASK_ARRIVAL for e in scenario.scheduled_events
            )
            cases.append(
                SuiteCase(
                    path.relative_to(LIBRARY).as_posix(),
                    title,
                    scenario,
                    90,
                    RunStatus.COMPLETED,
                    count,
                    count,
                )
            )
    if selection in {"all", "regression", *REGRESSION_GROUPS}:
        expectations = json.loads(EXPECTATIONS.read_text(encoding="utf-8"))
        for group, title in REGRESSION_GROUPS.items():
            if selection not in {"all", "regression", group}:
                continue
            folder = LIBRARY / "regression" / group
            entries = scenario_entries(folder)
            expected = {
                row["path"]: row for row in expectations if row["path"].startswith(f"{group}/")
            }
            if set(expected) != {f"{group}/{path.name}" for path, _ in entries}:
                raise ValueError(f"Перелік очікувань не відповідає сценаріям групи «{title}».")
            for path, scenario in entries:
                row = expected[f"{group}/{path.name}"]
                cases.append(
                    SuiteCase(
                        path.relative_to(LIBRARY).as_posix(),
                        title,
                        scenario,
                        row["max_time"],
                        RunStatus(row["status"]),
                        row["completed"],
                        row["total"],
                        row.get("charges"),
                        row.get("reassignments"),
                    )
                )
    if not cases:
        raise ValueError("Для вибраної групи немає сценаріїв.")
    return tuple(cases)


def _compare(case: SuiteCase, result: RunResult) -> tuple[str, ...]:
    m = result.metrics
    comparisons = (
        ("Стан запуску", result.status, case.expected_status),
        ("Виконані завдання", m.completed, case.expected_completed),
        ("Завдання, що надійшли", m.tasks_total, case.expected_total),
        ("Сеанси заряджання", m.charging_sessions, case.expected_charges),
        ("Перепризначення завдань", m.reassignments, case.expected_reassignments),
    )
    return tuple(
        f"{label} — очікувалося {expected}, отримано {actual}."
        for label, actual, expected in comparisons
        if expected is not None and actual != expected
    )


async def run_suite(
    selection: str,
    destination: Path,
    progress: Callable[[int, int, SuiteRun], None] | None = None,
    *,
    jobs: int = 1,
    catalog: Callable[[tuple[SuiteCase, ...]], None] | None = None,
    monitor: Callable[[SuiteCase, SimulationSnapshot], None] | None = None,
) -> tuple[SuiteRun, ...]:
    from robot_fleet.analytics.suite_report import write_report

    integer("jobs", jobs, minimum=1)
    cases = _cases(selection)
    slots = asyncio.Semaphore(min(jobs, len(cases)))
    finished = 0

    async def drive(index: int, case: SuiteCase) -> tuple[SuiteRun, tuple[str, ...]]:
        nonlocal finished
        last_update = float("-inf")
        warnings: tuple[str, ...] = ()

        def observe(snapshot: SimulationSnapshot) -> None:
            nonlocal last_update
            now = perf_counter()
            if monitor is not None and now - last_update >= 0.25:
                last_update = now
                monitor(case, snapshot)

        async with slots:
            try:
                async with SimulationEngine(
                    case.scenario,
                    run_id=f"suite-{index:03d}",
                    record_traffic=False,
                ) as engine:
                    result = await engine.run_until_complete(
                        max_sim_time=case.horizon, observe=observe if monitor else None
                    )
                    engine.assert_invariants()
                    if monitor is not None:
                        monitor(case, engine.snapshot())
            except (RuntimeError, ValueError) as error:
                run = SuiteRun(case, None, (f"Помилка симуляції — {error}",))
            else:
                warnings = engine.timing_warnings
                run = SuiteRun(case, result, _compare(case, result), engine.run_id)
            finished += 1
            if progress:
                progress(finished, len(cases), run)
        return run, warnings

    with output_directory(destination) as staging:
        if catalog is not None:
            catalog(cases)
        async with asyncio.TaskGroup() as workers:
            pending = [
                workers.create_task(drive(index, case)) for index, case in enumerate(cases, 1)
            ]
        completed = [job.result() for job in pending]
        runs = [run for run, _ in completed]
        with ExitStack() as files:
            tables = CsvTables(staging, files)
            for run, warnings in completed:
                if run.result is not None and run.run_id is not None:
                    tables.write_run(
                        run.case.scenario,
                        run.result.metrics,
                        run_id=run.run_id,
                        ticks=run.result.steps,
                        timing_warnings=warnings,
                        status=run.status,
                        condition=run.case.group,
                        horizon=run.case.horizon,
                    )
        write_json(
            staging / "suite.json",
            {
                "selection": selection,
                "scenarios": len(runs),
                "matched": sum(run.matched for run in runs),
                "runs": [run.to_dict() for run in runs],
            },
        )
        write_report(staging / "report.html", runs)
    return tuple(runs)


async def suite_command(
    selection: str, destination: Path, *, show_progress: bool, jobs: int = 1, watch: bool = False
) -> int:
    def emit(data: dict[str, Any]) -> None:
        print(json.dumps(data, ensure_ascii=False, separators=(",", ":")), flush=True)

    def progress(index: int, total: int, run: SuiteRun) -> None:
        emit(
            {
                "done": index,
                "total": total,
                "scenario": run.case.scenario.name,
                "path": run.case.path,
                "matched": run.matched,
                "status": run.status,
            }
        )

    def catalog(cases: tuple[SuiteCase, ...]) -> None:
        emit(
            {
                "cases": [
                    {"path": c.path, "scenario": c.scenario.name, "tasks": c.planned_tasks}
                    for c in cases
                ]
            }
        )

    def monitor(case: SuiteCase, snapshot: SimulationSnapshot) -> None:
        emit(
            {
                "path": case.path,
                "frame": encode_map(snapshot),
                "completed": sum(t.status == TaskState.COMPLETED for t in snapshot.tasks),
            }
        )

    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    assert task is not None
    signals = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, task.cancel)
        except (NotImplementedError, RuntimeError):
            continue
        signals.append(sig)
    try:
        runs = await run_suite(
            selection,
            destination,
            progress if show_progress or watch else None,
            jobs=jobs,
            catalog=catalog if watch else None,
            monitor=monitor if watch else None,
        )
    except asyncio.CancelledError:
        return 130
    finally:
        for sig in signals:
            loop.remove_signal_handler(sig)
    matched = sum(run.matched for run in runs)
    print(
        json.dumps(
            {"scenarios": len(runs), "matched": matched, "output": str(destination)},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return int(matched != len(runs))
