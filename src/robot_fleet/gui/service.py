"""Thread-confined application service; delegates all policy to the existing engine."""

from dataclasses import asdict, replace

from robot_fleet.analytics.evidence import Evidence, prepare
from robot_fleet.gui.commands import Command, CommandKind
from robot_fleet.gui.models import Frame, GuiState
from robot_fleet.models import Task
from robot_fleet.models.validation import number
from robot_fleet.simulation.csv_export import export_observation
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.export import write_json
from robot_fleet.simulation.scenarios import load_scenario


class SimulationService:
    """Own one engine on one asyncio loop. Widgets never receive this service."""

    def __init__(self, *, max_time: float = 600.0) -> None:
        number("max_time", max_time, positive=True)
        self.engine: SimulationEngine | None = None
        self.state = GuiState.NO_SCENARIO
        self.max_time = max_time
        self._sequence = 0
        self._cursor = 0
        self._generation = 0
        self._task_number = 0
        self._commands: list[dict[str, object]] = []
        self.outcome: RunStatus | None = None
        self._analytics: Evidence | None = None

    def frame(self) -> Frame:
        self._sequence += 1
        engine = self.engine
        if engine is None:
            return Frame(self._sequence, self.state, None, None, None)
        self._cursor, delta, omitted = engine.journal.tail_since(self._cursor, 500)
        member = next(iter(engine.agents.values()), None)
        snapshot, metrics = engine.snapshot(), engine.metrics()
        if self.outcome is not None and self.state in {
            GuiState.COMPLETED,
            GuiState.BLOCKED,
            GuiState.PAUSED,
        }:
            if self._analytics is None:
                self._analytics = prepare(
                    engine.scenario.name,
                    snapshot,
                    self.outcome,
                    metrics,
                    engine.journal.metric_events,
                )
        else:
            self._analytics = None
        return Frame(
            self._sequence,
            self.state,
            engine.scenario.name,
            snapshot,
            metrics,
            delta,
            engine.clock.speed,
            self.outcome,
            omitted,
            engine.timing_warnings,
            engine.occupancy is not None
            and engine.scenario.config.charging.enabled
            and bool(engine.chargers.stations),
            member.ownership.quorum if member is not None else 0,
            self._analytics,
        )

    def _require(self) -> SimulationEngine:
        if self.engine is None:
            raise ValueError("Load a scenario first")
        if self.state == GuiState.ERROR:
            raise ValueError("Reset or load a scenario after a runtime error")
        return self.engine

    async def apply(self, command: Command) -> None:
        kind = command.kind
        if kind == CommandKind.LOAD:
            assert command.path is not None
            scenario = load_scenario(command.path)
            if command.collision_safe:
                scenario = replace(
                    scenario,
                    config=replace(
                        scenario.config, motion=replace(scenario.config.motion, enabled=True)
                    ),
                )
            # Validate the candidate before replacing a healthy loaded generation.
            candidate = SimulationEngine(scenario, run_id=f"gui-{self._generation}")
            if self.engine is not None:
                await self.engine.close()
            self.engine = candidate
            self._generation += 1
            self._cursor = self._task_number = 0
            self._commands.clear()
            self.state = GuiState.READY
            self.outcome = None
            self._analytics = None
            return
        if kind == CommandKind.RESET:
            if self.engine is None:
                raise ValueError("Load a scenario first")
            await self.engine.reset()
            self._cursor = self._task_number = 0
            self._commands.clear()
            self.state = GuiState.READY
            self.outcome = None
            self._analytics = None
            return
        engine = self._require()
        record: dict[str, object] = {"at": engine.clock.time, "command": kind.value}
        if kind == CommandKind.START:
            if self.state in {GuiState.COMPLETED, GuiState.BLOCKED}:
                raise ValueError("Reset or change the scenario before resuming this outcome")
            engine.start()
            self.state = GuiState.RUNNING
            self._observe_outcome()
        elif kind == CommandKind.PAUSE:
            engine.pause()
            if self.state == GuiState.RUNNING:
                self.state = GuiState.PAUSED
        elif kind == CommandKind.STEP:
            if self.state not in {GuiState.READY, GuiState.PAUSED}:
                raise ValueError("Step requires READY or PAUSED")
            try:
                await engine.step()
            except Exception as error:
                raise RuntimeError(f"Simulation step failed: {error}") from error
            self.state = GuiState.PAUSED
            self._observe_outcome()
        elif kind == CommandKind.SPEED:
            assert command.speed is not None
            engine.clock.set_speed(command.speed)
            record["speed"] = command.speed
        elif kind in {
            CommandKind.MAINTENANCE,
            CommandKind.FAIL,
            CommandKind.RESTORE,
            CommandKind.DISCONNECT,
            CommandKind.RECONNECT,
        }:
            assert command.robot_id is not None
            action = {
                CommandKind.MAINTENANCE: engine.request_maintenance,
                CommandKind.FAIL: engine.fail_robot,
                CommandKind.RESTORE: engine.restore_robot,
                CommandKind.DISCONNECT: engine.disconnect_robot,
                CommandKind.RECONNECT: engine.reconnect_robot,
            }[kind]
            action(command.robot_id)
            record["robot_id"] = command.robot_id
            self._reopen()
        elif kind == CommandKind.ADD_TASK:
            assert command.task is not None
            description = command.task
            task_id = description.task_id
            if task_id is None:
                known = {t.id for t in engine.snapshot().tasks} | {
                    event.task.id
                    for event in engine.scenario.scheduled_events
                    if event.task is not None
                }
                while True:
                    self._task_number += 1
                    task_id = f"gui-task-{self._task_number:03}"
                    if task_id not in known:
                        break
            task = Task(
                task_id,
                description.position,
                priority=description.priority,
                created_at=engine.clock.time,
                service_duration=description.service_duration,
            )
            engine.grid.validate_cell(task.position, walkable=True)
            if task.position in engine.grid.chargers:
                raise ValueError("Task destination cannot be a charger slot")
            engine.add_task(task)
            record["task"] = asdict(task)
            self._reopen()
        elif kind in {CommandKind.ADD_OBSTACLE, CommandKind.REMOVE_OBSTACLE}:
            assert command.position is not None
            engine.edit_obstacle(command.position, add=kind == CommandKind.ADD_OBSTACLE)
            record["position"] = command.position
            self._reopen()
        elif kind == CommandKind.EXPORT_CSV:
            assert command.path is not None
            export_observation(
                command.path,
                engine,
                engine.metrics(),
                status=self.outcome or self.state,
                condition="interactive",
                horizon=engine.clock.time,
                commands=self._commands,
            )
            return
        elif kind == CommandKind.EXPORT:
            assert command.path is not None
            write_json(
                command.path,
                {
                    "scenario": engine.scenario.to_dict(),
                    "snapshot": engine.snapshot().to_dict(),
                    "metrics": engine.metrics().to_dict(),
                    "events": [asdict(event) for event in engine.events],
                    "commands": self._commands,
                    "gui_state": self.state.value,
                    "outcome": self.outcome,
                    "speed": engine.clock.speed,
                    "timing_warnings": engine.timing_warnings,
                },
            )
            return
        self._commands.append(record)

    def _reopen(self) -> None:
        if self.outcome is not None:
            self.state = GuiState.PAUSED
            self.outcome = None
            self._analytics = None

    def _observe_outcome(self) -> None:
        assert self.engine is not None
        self.outcome = self.engine.outcome
        if self.outcome is not None:
            self.engine.pause()
            self.state = (
                GuiState.COMPLETED if self.outcome == RunStatus.COMPLETED else GuiState.BLOCKED
            )

    async def advance(self) -> None:
        engine = self._require()
        if self.state != GuiState.RUNNING:
            return
        if engine.clock.time + engine.clock.tick_duration > self.max_time + 1e-12:
            engine.pause()
            self.state = GuiState.PAUSED
            self.outcome = RunStatus.TIME_LIMIT
            return
        await engine.step()
        self._observe_outcome()

    async def close(self) -> None:
        if self.engine is not None:
            await self.engine.close()
