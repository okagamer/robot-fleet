"""Headless simulation command implementation, separate from argument parsing."""

import argparse
from dataclasses import asdict, replace
from typing import Any

from robot_fleet.models.validation import integer, number
from robot_fleet.simulation.csv_export import export_observation
from robot_fleet.simulation.engine import RunResult, RunStatus, SimulationEngine
from robot_fleet.simulation.export import write_json as _save
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenarios import Scenario


async def simulate(scenario: Scenario, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    integer("max_steps", args.max_steps, minimum=1)
    number("max_time", args.max_time, positive=True)
    if args.steps is not None:
        integer("steps", args.steps, minimum=1)
    if (args.failure_at is None) != (args.failure_robot is None):
        raise ValueError("--failure-at and --failure-robot must be used together")
    config = scenario.config
    if args.collision_safe:
        config = replace(config, motion=replace(config.motion, enabled=True))
    communication = config.communication
    if args.packet_loss is not None:
        communication = replace(communication, packet_loss=args.packet_loss)
    if args.latency is not None:
        communication = replace(communication, latency=args.latency, jitter=0.0)
    if args.seed is not None:
        config = replace(config, seed=args.seed)
    scenario = replace(scenario, config=replace(config, communication=communication))
    if args.failure_at is not None:
        scenario = replace(
            scenario,
            scheduled_events=scenario.scheduled_events
            + (ScheduledAction(args.failure_at, ActionKind.ROBOT_FAILURE, args.failure_robot),),
        )
    async with SimulationEngine(scenario) as engine:
        if args.steps is not None:
            engine.start()
            for _ in range(args.steps):
                await engine.step()
            engine.pause()
            result = RunResult(RunStatus.STEP_LIMIT, args.steps, engine.metrics())
        else:
            result = await engine.run_until_complete(
                max_steps=args.max_steps, max_sim_time=args.max_time
            )
        report = {
            "scenario": scenario.name,
            "execution_profile": "M4_RESERVATIONS"
            if scenario.config.motion.enabled
            else "M3_LEGACY",
            "scheduled_events": scenario.to_dict().get("scheduled_events", []),
            "run_id": engine.run_id,
            "config": asdict(scenario.config),
            "timing_warnings": list(engine.timing_warnings),
            **result.to_dict(),
        }
        if args.csv_dir is not None:
            export_observation(
                args.csv_dir,
                engine,
                result.metrics,
                status=result.status,
                condition="simulate",
                horizon=engine.clock.time if args.steps is not None else args.max_time,
            )
        if args.output is not None:
            _save(args.output, report)
        if args.events is not None:
            _save(args.events, [asdict(event) for event in engine.events])
        if args.snapshot is not None:
            _save(args.snapshot, engine.snapshot().to_dict())
        return report, 0 if args.steps is not None or result.status == RunStatus.COMPLETED else 1
