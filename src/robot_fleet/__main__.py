"""Headless commands and optional desktop entry point."""

import argparse
import asyncio
import json
from pathlib import Path

from robot_fleet.gui.scenario_catalog import SUITE_SELECTIONS
from robot_fleet.navigation import astar
from robot_fleet.simulation import load_scenario
from robot_fleet.simulation.experiments import Condition, experiment


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Decentralized mobile robot fleet simulator")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="validate a JSON scenario")
    validate.add_argument("scenario", type=Path)
    plan = commands.add_parser("plan", help="plan a robot-to-task route; no simulation")
    plan.add_argument("scenario", type=Path)
    plan.add_argument("--robot", required=True, help="robot ID")
    plan.add_argument("--task", required=True, help="task ID")
    demo = commands.add_parser("network-demo", help="demonstrate communication and task ownership")
    demo.add_argument("--latency", type=float, default=0.0, help="fixed one-way simulated seconds")
    demo.add_argument("--packet-loss", type=float, default=0.0, help="probability in [0, 1]")
    demo.add_argument("--seed", type=int, default=0)
    simulation = commands.add_parser("simulate", help="run independent robots headlessly")
    simulation.add_argument("scenario", type=Path)
    mode = simulation.add_mutually_exclusive_group()
    mode.add_argument(
        "--until-complete", action="store_true", help="bounded completion run (default)"
    )
    mode.add_argument("--steps", type=int, help="execute exactly this many ticks")
    simulation.add_argument(
        "--max-time", type=float, default=300.0, help="absolute virtual horizon"
    )
    simulation.add_argument("--max-steps", type=int, default=10_000)
    simulation.add_argument("--seed", type=int)
    simulation.add_argument("--latency", type=float)
    simulation.add_argument("--packet-loss", type=float)
    simulation.add_argument("--failure-at", type=float)
    simulation.add_argument("--failure-robot")
    simulation.add_argument(
        "--collision-safe",
        action="store_true",
        help="enable cell reservations and charging on an existing scenario",
    )
    simulation.add_argument("--output", type=Path, help="save summary/configuration JSON")
    simulation.add_argument("--events", type=Path, help="save structured events JSON")
    simulation.add_argument("--snapshot", type=Path, help="save final world/local replicas JSON")
    simulation.add_argument("--csv-dir", type=Path, help="export run, task and robot tables")
    batch = commands.add_parser("experiment", help="run a paired, fixed-horizon experiment")
    batch.add_argument("scenario", type=Path)
    batch.add_argument("--output", type=Path, required=True, help="new or empty output directory")
    batch.add_argument("--horizon", type=float, required=True, help="virtual seconds per run")
    batch.add_argument("--max-steps", type=int, default=10_000, help="per-run tick budget")
    batch.add_argument("--seeds", nargs="+", type=int, required=True)
    batch.add_argument(
        "--conditions",
        nargs="+",
        type=Condition,
        choices=list(Condition),
        default=[Condition.BASELINE],
    )
    batch.add_argument("--failure-at", type=float)
    batch.add_argument("--failure-robot")
    suite = commands.add_parser("scenario-suite", help="прогнати набір сценаріїв і зберегти звіт")
    suite.add_argument("--group", choices=tuple(SUITE_SELECTIONS), default="all")
    suite.add_argument("--output", type=Path, required=True, help="нова або порожня папка звіту")
    suite.add_argument("--progress", action="store_true", help=argparse.SUPPRESS)
    suite.add_argument("--jobs", type=int, default=1, help="кількість одночасних симуляцій")
    suite.add_argument("--watch", action="store_true", help=argparse.SUPPRESS)
    gui = commands.add_parser("gui", help="відкрити вікно симулятора")
    gui.add_argument("--scenario", type=Path, help="шлях до сценарію JSON")
    gui.add_argument("--collision-safe", action="store_true", help="увімкнути резервування клітин")
    gui.add_argument("--smoke-seconds", type=float, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.command == "scenario-suite":
            from robot_fleet.simulation.scenario_suite import suite_command

            return asyncio.run(
                suite_command(
                    args.group,
                    args.output,
                    show_progress=args.progress,
                    jobs=args.jobs,
                    watch=args.watch,
                )
            )
        if args.command == "gui":
            from robot_fleet.models.validation import number

            if args.smoke_seconds is not None:
                number("smoke_seconds", args.smoke_seconds, positive=True)
            try:
                from robot_fleet.gui.app import launch
            except ModuleNotFoundError as error:
                if error.name is not None and error.name.startswith(("PySide6", "shiboken6")):
                    parser.error(
                        "Для графічного режиму встановіть пакет: pip install 'robot-fleet[gui]'"
                    )
                raise
            return launch(
                args.scenario, collision_safe=args.collision_safe, smoke_seconds=args.smoke_seconds
            )
        if args.command == "network-demo":
            from robot_fleet.communication.demo import network_demo

            result = asyncio.run(
                network_demo(
                    latency=args.latency,
                    packet_loss=args.packet_loss,
                    seed=args.seed,
                )
            )
            print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
            return 0
        scenario = load_scenario(args.scenario)
        if args.command == "experiment":
            asyncio.run(
                experiment(
                    scenario,
                    args.output,
                    conditions=args.conditions,
                    seeds=args.seeds,
                    horizon=args.horizon,
                    max_steps=args.max_steps,
                    failure_at=args.failure_at,
                    failure_robot=args.failure_robot,
                )
            )
            print(
                json.dumps(
                    {"runs": len(args.seeds) * len(args.conditions), "output": str(args.output)},
                    sort_keys=True,
                )
            )
            return 0
        if args.command == "simulate":
            from robot_fleet.simulation.cli import simulate

            report, status = asyncio.run(simulate(scenario, args))
            print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
            return status
        if args.command == "validate":
            print(
                json.dumps(
                    {
                        "name": scenario.name,
                        "robots": len(scenario.robots),
                        "tasks": len(scenario.tasks),
                        "width": scenario.grid.width,
                        "height": scenario.grid.height,
                    },
                    sort_keys=True,
                )
            )
            return 0
        robots = {r.id: r for r in scenario.robots}
        tasks = {t.id: t for t in scenario.tasks}
        if args.robot not in robots or args.task not in tasks:
            raise ValueError("unknown robot or task ID")
        path = astar(scenario.grid, robots[args.robot].position, tasks[args.task].position)
        print(
            json.dumps(
                {
                    "path": path,
                    "distance": None if path is None else len(path) - 1,
                    "map_revision": scenario.grid.revision,
                },
                sort_keys=True,
            )
        )
        return 1 if path is None else 0
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
