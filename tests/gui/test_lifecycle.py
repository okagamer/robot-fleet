import subprocess
import sys
from dataclasses import replace

import pytest

pytest.importorskip("PySide6")

from robot_fleet.gui.commands import Command, CommandKind
from robot_fleet.gui.models import GuiState
from robot_fleet.gui.service import SimulationService
from robot_fleet.gui.worker import SimulationWorker
from tests.gui.test_dashboard import DEMO, click, load

pytestmark = pytest.mark.gui


def test_runtime_failure_freezes_and_reset_recovers(window, wait, monkeypatch):
    original = SimulationService.advance
    errors = []

    async def failing(service):
        if not errors:
            errors.append(True)
            raise RuntimeError("injected runtime fault")
        await original(service)

    monkeypatch.setattr(SimulationService, "advance", failing)
    load(window, wait)
    click(window.controls.start)
    wait(lambda: window.frame.state == GuiState.ERROR)
    assert window.last_failure.fatal and "RuntimeError" in window.last_failure.traceback
    assert not window.controls.start.isEnabled() and window.controls.reset.isEnabled()
    previous = window.frame.snapshot.run_id
    click(window.controls.reset)
    wait(lambda: window.frame.state == GuiState.READY and window.frame.snapshot.run_id != previous)
    click(window.controls.start)
    wait(lambda: window.frame.snapshot.ticks >= 1)


def test_command_queue_backpressure_and_prestart_stop(qapp):
    worker = SimulationWorker()
    for _ in range(256):
        worker.submit(Command(CommandKind.PAUSE))
    with pytest.raises(ValueError, match="queue is full"):
        worker.submit(Command(CommandKind.PAUSE))
    worker.request_shutdown()
    with pytest.raises(ValueError, match="stopping"):
        worker.submit(Command(CommandKind.PAUSE))
    worker.start()
    assert worker.wait(3000)


def test_worker_does_not_send_unbounded_unacknowledged_frames(qapp, wait):
    worker = SimulationWorker()
    frames = []
    worker.frame_ready.connect(frames.append)
    worker.start()
    try:
        worker.submit(Command(CommandKind.LOAD, path=DEMO))
        wait(lambda: len(frames) == 1)
        # Deliberately do not acknowledge the frame as a slow consumer.
        worker.submit(Command(CommandKind.START))
        from PySide6.QtTest import QTest

        QTest.qWait(200)
        assert len(frames) == 1
        worker.frame_received()
        wait(lambda: len(frames) == 2)
    finally:
        worker.request_shutdown()
        assert worker.wait(3000)


def test_error_export_and_invalid_scenario_messages(window, wait, tmp_path):
    load(window, wait)
    window.send(Command(CommandKind.EXPORT, path=tmp_path / "absent" / "data.json"))
    wait(lambda: window.last_failure is not None)
    assert window.frame.state == GuiState.READY and not window.last_failure.fatal
    assert window.last_failure.traceback
    bad = tmp_path / "bad.json"
    bad.write_text('{"wrong": true}')
    old = window.frame.snapshot.run_id
    window.load_scenario(bad)
    wait(lambda: "field" in window.last_failure.message)
    assert window.frame.snapshot.run_id == old


def test_removed_body_is_not_rendered_but_audit_table_remains(window, wait):
    load(window, wait)
    snapshot = window.frame.snapshot
    view = window.view
    view.repaint()
    assert any(hit.entity == ("robot", "r3") for hit in view._hits)
    altered = replace(
        snapshot,
        occupancy=tuple((robot, pos) for robot, pos in snapshot.occupancy if robot != "r3"),
    )
    view.render_snapshot(altered)
    view.repaint()
    assert all(hit.entity != ("robot", "r3") for hit in view._hits)
    assert window.robot_table.rowCount() == 5


def test_cli_launch_really_starts_qt_event_loop_and_closes(tmp_path):
    import os

    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "robot_fleet",
            "gui",
            "--scenario",
            str(DEMO),
            "--collision-safe",
            "--smoke-seconds",
            ".4",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr and "Destroyed while" not in result.stderr


def test_packaged_demo_action(window, wait):
    window.load_demo()
    wait(lambda: window.frame is not None and window.frame.state == GuiState.READY)
    assert window.frame.scenario_name == "m5-thesis-demo"


def test_stop_with_commands_pending(window, wait):
    load(window, wait)
    for _ in range(50):
        window.send(Command(CommandKind.SPEED, speed=2))
    window.close()
    wait(lambda: not window.controller.worker.isRunning() and not window.isVisible())
