"""Qt-free application boundary tests; these also run in core-only installs."""

import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from robot_fleet.gui.commands import Command, CommandKind, TaskInput
from robot_fleet.gui.models import GuiState
from robot_fleet.gui.service import SimulationService
from robot_fleet.models import RobotState
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.scenarios import load_scenario

DEMO = Path("examples/scenarios/m5_gui_demo.json")


@pytest.mark.parametrize("kind", list(CommandKind))
def test_command_shapes(kind):
    kwargs = {
        CommandKind.LOAD: {"path": DEMO},
        CommandKind.EXPORT: {"path": Path("out.json")},
        CommandKind.EXPORT_CSV: {"path": Path("tables")},
        CommandKind.SPEED: {"speed": 2},
        CommandKind.MAINTENANCE: {"robot_id": "r3"},
        CommandKind.FAIL: {"robot_id": "r3"},
        CommandKind.RESTORE: {"robot_id": "r3"},
        CommandKind.DISCONNECT: {"robot_id": "r3"},
        CommandKind.RECONNECT: {"robot_id": "r3"},
        CommandKind.ADD_TASK: {"task": TaskInput((3, 3))},
        CommandKind.ADD_OBSTACLE: {"position": (3, 3)},
        CommandKind.REMOVE_OBSTACLE: {"position": (3, 3)},
    }.get(kind, {})
    command = Command(kind, **kwargs)
    with pytest.raises(FrozenInstanceError):
        command.kind = CommandKind.PAUSE
    if kwargs:
        with pytest.raises(ValueError):
            Command(kind)
    with pytest.raises(ValueError):
        Command(kind, path=DEMO, speed=2)


@pytest.mark.parametrize("value", [-1, 0, float("nan"), float("inf"), True])
def test_invalid_speed(value):
    with pytest.raises(ValueError):
        Command(CommandKind.SPEED, speed=value)


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(position=(-1, 0)),
        dict(position=(True, 0)),
        dict(position=(1, 1), priority=-1),
        dict(position=(1, 1), service_duration=-1),
        dict(position=(1, 1), task_id=""),
    ],
)
def test_invalid_task_description(kwargs):
    with pytest.raises(ValueError):
        TaskInput(**kwargs)


@pytest.mark.asyncio
async def test_service_controls_and_immutable_detached_frames():
    service = SimulationService()
    assert service.frame().state == GuiState.NO_SCENARIO
    with pytest.raises(ValueError):
        await service.apply(Command(CommandKind.START))
    try:
        await service.apply(Command(CommandKind.LOAD, path=DEMO))
        before = service.frame()
        assert before.state == GuiState.READY and before.snapshot.collision_safe
        await service.apply(Command(CommandKind.STEP))
        assert service.frame().snapshot.time == 0.1
        await service.apply(Command(CommandKind.START))
        await service.advance()
        await service.apply(Command(CommandKind.PAUSE))
        frozen = service.frame()
        await service.advance()
        assert service.frame().snapshot == frozen.snapshot
        assert before.snapshot.time == 0
        with pytest.raises(FrozenInstanceError):
            before.snapshot.time = 20
        await service.apply(Command(CommandKind.RESET))
        after = service.frame()
        assert after.state == GuiState.READY and after.snapshot.time == 0
        assert after.snapshot.run_id != before.snapshot.run_id
        assert after.snapshot.robots == before.snapshot.robots
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_failed_load_retains_old_generation(tmp_path):
    service = SimulationService()
    try:
        await service.apply(Command(CommandKind.LOAD, path=DEMO))
        before = service.frame().snapshot
        with pytest.raises(OSError):
            await service.apply(Command(CommandKind.LOAD, path=tmp_path / "missing"))
        assert service.frame().snapshot == before
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_fail_restore_and_runtime_commands_export_full_core_observation(tmp_path):
    service = SimulationService()
    try:
        await service.apply(Command(CommandKind.LOAD, path=DEMO))
        await service.apply(Command(CommandKind.FAIL, robot_id="r3"))
        assert (
            next(r for r in service.frame().snapshot.robots if r.id == "r3").state
            == RobotState.FAILED
        )
        await service.apply(Command(CommandKind.RESTORE, robot_id="r3"))
        await service.apply(
            Command(CommandKind.ADD_TASK, task=TaskInput((13, 9), service_duration=0.2))
        )
        await service.apply(Command(CommandKind.ADD_TASK, task=TaskInput((13, 8))))
        tasks = service.frame().snapshot.tasks
        assert {"gui-task-001", "gui-task-002"} <= {t.id for t in tasks}
        await service.apply(Command(CommandKind.ADD_OBSTACLE, position=(6, 9)))
        assert (6, 9) in service.frame().snapshot.grid.obstacles
        await service.apply(Command(CommandKind.REMOVE_OBSTACLE, position=(6, 9)))
        with pytest.raises(ValueError):
            await service.apply(Command(CommandKind.ADD_OBSTACLE, position=(1, 1)))
        with pytest.raises(ValueError):
            await service.apply(Command(CommandKind.ADD_TASK, task=TaskInput((0, 0))))
        out = tmp_path / "report.json"
        await service.apply(Command(CommandKind.EXPORT, path=out))
        data = json.loads(out.read_text())
        assert data["metrics"] == json.loads(json.dumps(service.engine.metrics().to_dict()))
        assert len(data["events"]) == len(service.engine.events)
        assert data["snapshot"]["collision_safe"]
        assert len(data["commands"]) == 6
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_speed_does_not_change_core_outcome():
    async def run(speed):
        service = SimulationService()
        try:
            await service.apply(Command(CommandKind.LOAD, path=DEMO))
            await service.apply(Command(CommandKind.SPEED, speed=speed))
            await service.apply(Command(CommandKind.START))
            for _ in range(20):
                await service.advance()
            await service.apply(Command(CommandKind.PAUSE))
            frame = service.frame()
            return frame.snapshot, frame.metrics, service.engine.events
        finally:
            await service.close()

    assert await run(0.25) == await run(10)


@pytest.mark.asyncio
async def test_completion_and_reopen_by_task():
    service = SimulationService()
    try:
        await service.apply(
            Command(CommandKind.LOAD, path=Path("examples/scenarios/m4_charging_demo.json"))
        )
        await service.apply(Command(CommandKind.START))
        for _ in range(200):
            await service.advance()
            if service.state == GuiState.COMPLETED:
                break
        assert service.state == GuiState.COMPLETED
        assert service.frame().metrics.completed == 4
        with pytest.raises(ValueError):
            await service.apply(Command(CommandKind.START))
        await service.apply(
            Command(CommandKind.ADD_TASK, task=TaskInput((8, 1), service_duration=0.1))
        )
        assert service.state == GuiState.PAUSED
        await service.apply(Command(CommandKind.START))
        assert service.state == GuiState.RUNNING
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_horizon_and_step_while_running_rejection():
    service = SimulationService(max_time=0.2)
    try:
        await service.apply(Command(CommandKind.LOAD, path=DEMO))
        await service.apply(Command(CommandKind.START))
        with pytest.raises(ValueError):
            await service.apply(Command(CommandKind.STEP))
        for _ in range(3):
            await service.advance()
        assert service.frame().outcome == RunStatus.TIME_LIMIT and service.state == GuiState.PAUSED
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_frame_event_batch_is_bounded_but_export_is_not(tmp_path):
    service = SimulationService()
    try:
        await service.apply(Command(CommandKind.LOAD, path=DEMO))
        await service.apply(Command(CommandKind.START))
        for _ in range(100):
            await service.advance()
        frame = service.frame()
        assert len(frame.events) <= 500 and frame.omitted_events > 0
        assert not service.frame().events
        out = tmp_path / "all.json"
        await service.apply(Command(CommandKind.EXPORT, path=out))
        assert len(json.loads(out.read_text())["events"]) > 500
    finally:
        await service.close()


def test_embedded_demo_matches_example_and_core_only_namespace():
    import robot_fleet.gui
    from robot_fleet.gui import service

    assert (Path(robot_fleet.gui.__file__).with_name("demo.json")).read_bytes() == DEMO.read_bytes()
    assert not hasattr(service, "QApplication")


@pytest.mark.asyncio
async def test_demo_headless_completion_and_interactive_failure_recovery():
    scenario = load_scenario(DEMO)
    async with SimulationEngine(scenario) as engine:
        for _ in range(15):
            await engine.step()
        active = next(
            robot.id
            for robot in engine.snapshot().robots
            if robot.state == RobotState.MOVING and robot.current_task is not None
        )
        engine.fail_robot(active)
        for _ in range(250):
            await engine.step()
        assert engine.metrics().reassignments > 0
        engine.restore_robot(active)
        result = await engine.run_until_complete(max_sim_time=180)
        assert result.status == RunStatus.COMPLETED and result.metrics.completed == 8
        assert result.metrics.charging_sessions >= 2


@pytest.mark.asyncio
async def test_outcome_public_observation_matches_driver():
    scenario = replace(load_scenario(DEMO), tasks=(), robots=())
    async with SimulationEngine(scenario) as engine:
        assert engine.outcome == RunStatus.COMPLETED
        assert (await engine.run_until_complete()).status == engine.outcome
