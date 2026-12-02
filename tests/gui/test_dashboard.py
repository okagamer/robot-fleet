import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest

from robot_fleet.gui.commands import Command, CommandKind, TaskInput
from robot_fleet.gui.dialogs import AddTaskDialog
from robot_fleet.gui.models import GuiState
from robot_fleet.models import Robot, RobotState, Task
from robot_fleet.simulation.scenarios import load_scenario, save_scenario

pytestmark = pytest.mark.gui
DEMO = Path("examples/scenarios/m5_gui_demo.json")


def load(window, wait, path=DEMO):
    window.load_scenario(path)
    wait(
        lambda: (
            window.frame is not None
            and window.frame.state == GuiState.READY
            and window.frame.snapshot is not None
        )
    )


def click(button):
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)


def test_window_and_snapshot_tables_metrics(window, wait):
    load(window, wait)
    assert (
        window.isVisible()
        and window.robot_table.rowCount() == 5
        and window.task_table.rowCount() == 8
    )
    window.view.repaint()
    entities = {hit.entity for hit in window.view._hits}
    assert sum(entity is not None and entity[0] == "robot" for entity in entities) == 5
    assert sum(entity is not None and entity[0] == "task" for entity in entities) == 8
    assert sum(entity is not None and entity[0] == "station" for entity in entities) == 2
    assert window.metrics_panel.values["tasks_total"].text() == "8"
    assert "M4 · Резервування клітин" in window.profile.text()
    assert window.controls.start.isEnabled() and not window.controls.pause.isEnabled()


def test_buttons_start_pause_step_reset(window, wait):
    load(window, wait)
    click(window.controls.start)
    wait(lambda: window.frame.state == GuiState.RUNNING and window.frame.snapshot.ticks >= 3)
    assert not window.controls.step.isEnabled() and window.controls.pause.isEnabled()
    click(window.controls.pause)
    wait(lambda: window.frame.state == GuiState.PAUSED)
    ticks = window.frame.snapshot.ticks
    QTest.qWait(150)
    assert window.frame.snapshot.ticks == ticks
    click(window.controls.step)
    wait(lambda: window.frame.snapshot.ticks == ticks + 1)
    click(window.controls.reset)
    wait(lambda: window.frame.state == GuiState.READY and window.frame.snapshot.ticks == 0)


def test_speed_and_selection_and_inspector(window, wait):
    load(window, wait)
    window.controls.speed.setCurrentIndex(5)
    wait(lambda: window.frame.speed == 10)
    window.robot_table.selectRow(2)
    assert window.selected == ("robot", "r3")
    assert window.view.entity == ("robot", "r3")
    assert "Заряд: 100,0%" in window.inspector.toPlainText()
    window.task_table.selectRow(0)
    assert window.selected == ("task", "t01")
    assert window.view.entity == ("task", "t01")
    window.station_table.selectRow(0)
    assert window.selected[0] == "station" and "Місткість: 1" in window.inspector.toPlainText()


def test_fail_restore_add_task_and_export(window, wait, tmp_path):
    load(window, wait)
    window.select_entity("robot", "r3")
    click(window.fail_button)
    wait(
        lambda: (
            next(r for r in window.frame.snapshot.robots if r.id == "r3").state == RobotState.FAILED
        )
    )
    assert window.restore_button.isEnabled()
    click(window.restore_button)
    wait(
        lambda: (
            next(r for r in window.frame.snapshot.robots if r.id == "r3").state == RobotState.IDLE
        )
    )
    window.send(Command(CommandKind.ADD_TASK, task=TaskInput((13, 9), task_id="interactive")))
    wait(lambda: window.task_table.rowCount() == 9)
    out = tmp_path / "export.json"
    command = Command(CommandKind.EXPORT, path=out)
    acknowledgements = []
    window.controller.acknowledged.connect(acknowledgements.append)
    window.send(command)
    wait(lambda: (command, True) in acknowledgements)
    assert json.loads(out.read_text())["metrics"]["tasks_total"] == 9


def test_task_dialog_validates_and_constructs_payload(qapp):
    grid = load_scenario(DEMO).grid
    dialog = AddTaskDialog(grid, (3, 4))
    assert dialog.description().position == (3, 4)
    dialog.task_id.setText("presented-task")
    dialog.priority.setValue(3)
    assert dialog.description().task_id == "presented-task"
    dialog.task_id.setText("")
    assert dialog.description().task_id is None
    dialog.deleteLater()


def test_map_obstacle_editing_and_invalid_error(window, wait):
    load(window, wait)
    window.edit_mode.setCurrentIndex(1)
    window._edit_cell(6, 9)
    wait(lambda: (6, 9) in window.frame.snapshot.grid.obstacles)
    window.edit_mode.setCurrentIndex(2)
    window._edit_cell(6, 9)
    wait(lambda: (6, 9) not in window.frame.snapshot.grid.obstacles)
    window.edit_mode.setCurrentIndex(1)
    window._edit_cell(1, 1)
    wait(lambda: window.last_failure is not None)
    assert window.error_banner.isVisible() and "robot" in window.last_failure.message
    assert window.frame.state == GuiState.READY


@pytest.mark.parametrize("cycles", [2, 5])
def test_repeated_start_pause_reset_no_duplicate_threads(window, wait, cycles):
    load(window, wait)
    worker = window.controller.worker
    for _ in range(cycles):
        run_id = window.frame.snapshot.run_id
        click(window.controls.start)
        wait(lambda: window.frame.snapshot.ticks >= 1)
        click(window.controls.pause)
        wait(lambda: window.frame.state == GuiState.PAUSED)
        click(window.controls.reset)
        wait(
            lambda run_id=run_id: (
                window.frame.state == GuiState.READY and window.frame.snapshot.run_id != run_id
            )
        )
        assert window.frame.snapshot.time == 0 and window.controller.worker is worker


def test_signals_arrive_on_gui_thread_and_frame_flow_is_bounded(window, wait):
    load(window, wait)
    observed = []
    window.controller.updated.connect(lambda frame: observed.append(threading.get_ident()))
    window.send(Command(CommandKind.SPEED, speed=10))
    click(window.controls.start)
    wait(lambda: len(observed) >= 5)
    assert set(observed) == {threading.get_ident()}
    assert len(observed) < 30


def test_3d_scene_renders_new_routes_and_visibility(window, wait):
    load(window, wait)
    initial = window.frame.snapshot
    updated = replace(
        initial,
        robots=tuple(replace(r, route=((12, 2),)) if r.id == "r3" else r for r in initial.robots),
    )
    view = window.view
    view.render_snapshot(updated)
    with_routes = view.grab().toImage()
    assert view.snapshot is updated
    view.routes_visible = False
    assert view.grab().toImage() != with_routes
    window._routes(True)
    assert view.routes_visible
    window._reservations(True)
    assert view.reservations_visible


def test_3d_view_tracks_running_snapshot_and_keeps_selection(window, wait):
    load(window, wait)
    window.select_entity("robot", "r3")
    spatial = window.view
    assert spatial.isVisible()
    assert spatial.entity == ("robot", "r3")
    wait(lambda: any(hit.entity == ("robot", "r5") for hit in spatial._hits))
    hit = [hit for hit in spatial._hits if hit.entity == ("robot", "r5")][-1]
    QTest.mouseClick(
        spatial, Qt.MouseButton.LeftButton, pos=hit.shape.boundingRect().center().toPoint()
    )
    assert window.selected == ("robot", "r5")
    click(window.controls.start)
    wait(lambda: spatial.snapshot.ticks >= 4 and window.frame.state == GuiState.RUNNING)
    assert spatial.entity == ("robot", "r5")
    assert window.frame.state == GuiState.RUNNING


def test_3d_orbit_and_obstacle_edit_at_an_angle(window, wait):
    load(window, wait)
    spatial = window.view
    camera = spatial.camera
    start = QPoint(spatial.width() // 2, spatial.height() // 2)
    end = start + QPoint(75, -35)
    QTest.mousePress(spatial, Qt.MouseButton.RightButton, pos=start)
    QTest.mouseMove(spatial, end)
    QTest.mouseRelease(spatial, Qt.MouseButton.RightButton, pos=end)
    assert spatial.camera.yaw != camera.yaw and spatial.camera.elevation != camera.elevation

    window._routes(False)
    window._reservations(True)
    assert not spatial.routes_visible and spatial.reservations_visible
    window.edit_mode.setCurrentIndex(1)
    grid_cell = (6, 1)
    origin, scale = spatial._viewport(spatial.snapshot)
    pos = origin + spatial.camera.project(6.5, 1.5, 0) * scale
    spatial.repaint()
    QTest.mouseClick(spatial, Qt.MouseButton.LeftButton, pos=pos.toPoint())
    wait(lambda: grid_cell in spatial.snapshot.grid.obstacles)

    window.edit_mode.setCurrentIndex(2)
    spatial.repaint()
    top = origin + spatial.camera.project(6.5, 1.5, 0.73) * scale
    QTest.mouseClick(spatial, Qt.MouseButton.LeftButton, pos=top.toPoint())
    wait(lambda: grid_cell not in spatial.snapshot.grid.obstacles)


def test_invalid_load_preserves_loaded_scenario(window, wait, tmp_path):
    load(window, wait)
    original = window.frame.snapshot.run_id
    window.load_scenario(tmp_path / "missing.json")
    wait(lambda: window.last_failure is not None)
    assert window.frame.snapshot.run_id == original
    assert window.controls.start.isEnabled()


@pytest.mark.parametrize("size", [3, 5, 10, 20])
def test_scale_live_worker_and_gui_timer_responsiveness(window, wait, tmp_path, size):
    source = load_scenario(DEMO)
    # Open map supports distinct spawns and avoids introducing a new planning algorithm.
    from robot_fleet.navigation.grid import GridMap

    source = replace(
        source,
        name=f"gui-scale-{size}",
        grid=GridMap(22, 5),
        stations=(),
        config=replace(source.config, charging=replace(source.config.charging, enabled=False)),
        robots=tuple(Robot(f"r{i:02}", (i, 0)) for i in range(size)),
        tasks=(Task("job", (20, 4), service_duration=1),),
    )
    path = tmp_path / "scale.json"
    save_scenario(source, path)
    load(window, wait, path)
    timer = QTimer()
    timer.setInterval(10)
    pulses = []
    timer.timeout.connect(lambda: pulses.append(time.monotonic()))
    timer.start()
    try:
        window.send(Command(CommandKind.SPEED, speed=10))
        click(window.controls.start)
        wait(lambda: window.frame.snapshot.ticks >= 15, timeout=10)
    finally:
        timer.stop()
    assert window.robot_table.rowCount() == size and len(pulses) > 3
    # Loose stall detector, not a reference-hardware responsiveness benchmark.
    assert max((b - a for a, b in zip(pulses, pulses[1:], strict=False)), default=0) < 1


def test_active_failure_reallocation_and_charging_visible(window, wait):
    load(window, wait)
    window.send(Command(CommandKind.SPEED, speed=10))
    click(window.controls.start)
    wait(
        lambda: any(
            r.state == RobotState.MOVING and r.current_task is not None
            for r in window.frame.snapshot.robots
        )
    )
    click(window.controls.pause)
    wait(lambda: window.frame.state == GuiState.PAUSED)
    active = next(
        r.id
        for r in window.frame.snapshot.robots
        if r.state == RobotState.MOVING and r.current_task is not None
    )
    window.select_entity("robot", active)
    click(window.fail_button)
    wait(
        lambda: (
            next(r for r in window.frame.snapshot.robots if r.id == active).state
            == RobotState.FAILED
        )
    )
    states = []
    window.controller.updated.connect(
        lambda frame: states.extend(r.state for r in frame.snapshot.robots)
    )
    click(window.controls.start)
    wait(lambda: window.frame.metrics.reassignments >= 1, timeout=15)
    assert RobotState.CHARGING in states
    assert any(event.kind.value == "TASK_REALLOCATED" for event in window.event_log.history)
    window.select_entity("robot", active)
    click(window.restore_button)
    wait(
        lambda: (
            next(r for r in window.frame.snapshot.robots if r.id == active).state
            != RobotState.FAILED
        )
    )


def test_explicit_legacy_warning_and_profile_override(window, wait):
    path = Path("examples/scenarios/m3_demo.json")
    load(window, wait, path)
    assert "M3 · Захист від зіткнень вимкнено" in window.profile.text()
    previous = window.frame.snapshot.run_id
    window.load_scenario(path, collision_safe=True)
    wait(lambda: window.frame.snapshot.run_id != previous and window.frame.snapshot.collision_safe)
    assert "M4 · Резервування клітин" in window.profile.text()


def test_close_running_worker_without_thread_warning(window, wait):
    load(window, wait)
    click(window.controls.start)
    wait(lambda: window.frame.state == GuiState.RUNNING)
    window.close()
    wait(lambda: not window.controller.worker.isRunning() and not window.isVisible())


def test_file_menu_exports_csv_bundle(window, wait, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    load(window, wait)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    window.csv_action.trigger()
    wait(lambda: (tmp_path / "robots.csv").is_file())
    assert (tmp_path / "runs.csv").is_file() and (tmp_path / "tasks.csv").is_file()


def test_radio_menu_preserves_selected_robot_and_exports_accepted_commands(window, wait, tmp_path):
    load(window, wait)
    window.select_entity("robot", "r3")
    assert window.disconnect_action.isEnabled() and not window.reconnect_action.isEnabled()
    window.disconnect_action.trigger()
    wait(lambda: window.reconnect_action.isEnabled())
    assert "Стан: Поза мережею" in window.inspector.toPlainText()
    assert not window.disconnect_action.isEnabled()
    window.reconnect_action.trigger()
    wait(lambda: window.disconnect_action.isEnabled())
    assert "Стан: Вільний" in window.inspector.toPlainText()
    window.select_entity("task", "t01")
    assert not window.disconnect_action.isEnabled() and not window.reconnect_action.isEnabled()
    window.send(Command(CommandKind.EXPORT_CSV, path=tmp_path))
    metadata = tmp_path / "metadata/run-0001.json"
    wait(metadata.exists)
    records = json.loads(metadata.read_text())["commands"]
    assert [(r["command"], r["robot_id"]) for r in records] == [
        ("DISCONNECT", "r3"),
        ("RECONNECT", "r3"),
    ]


def test_ukrainian_controls_events_and_task_dialog(window, wait):
    from PySide6.QtWidgets import QDialogButtonBox

    from robot_fleet.gui.uk import event_details, label
    from robot_fleet.models.events import EventKind

    load(window, wait)
    assert window.controls.start.text() == "Запустити"
    assert window.run_state.text() == "Готово до запуску"
    assert window.robot_table.item(0, 1).text() == "Вільний"
    assert all(label(event) != event.value for event in EventKind)
    assert (
        event_details((("robot_id", "READY"), ("to", "MOVING")))
        == "Робот: READY · Стало: Рухається"
    )
    dialog = AddTaskDialog(window.frame.snapshot.grid)
    buttons = dialog.findChild(QDialogButtonBox)
    assert "Скасувати" in buttons.button(QDialogButtonBox.StandardButton.Cancel).text()
    dialog.duration.setValue(0)
    dialog._validate()
    assert "Тривалість" in dialog.error.text()


def test_maintenance_control_updates_inspector_and_export(window, wait, tmp_path):
    load(window, wait)
    window.select_entity("robot", "r3")
    assert window.maintenance_button.isEnabled()
    window.maintenance_button.click()
    wait(lambda: "Обслуговування: залишилося 5,0 с" in window.inspector.toPlainText())
    assert not window.maintenance_button.isEnabled()
    window.send(Command(CommandKind.EXPORT_CSV, path=tmp_path))
    metadata = tmp_path / "metadata/run-0001.json"
    wait(metadata.exists)
    assert json.loads(metadata.read_text())["commands"][-1]["command"] == "MAINTENANCE"


def test_connection_overview_and_selection_follow_real_faults(window, wait):
    load(window, wait)
    assert window.connected_count.text() == "5 / 5" and window.task_count.text() == "0 / 8"
    for robot_id in ("r1", "r4", "r5"):
        window.send(Command(CommandKind.FAIL, robot_id=robot_id))
    wait(lambda: window.connected_count.text() == "2 / 5")
    assert window.advisory.isVisible() and "голосів: 3" in window.advisory.text()
    window.select_entity("robot", "r1")
    assert "зупинений" in window.context_note.text()
    assert window.view.entity == ("robot", "r1")
    window.restore_button.click()
    wait(lambda: window.connected_count.text() == "3 / 5")
    assert not window.advisory.isVisible()
    window.select_entity("task", "t01")
    assert window.tabs.currentWidget() is window.task_table and not window.battery.isVisible()
    assert window.view.entity == ("task", "t01")


def test_compact_layout_keeps_map_controls_and_user_legend_choice(window, wait):
    load(window, wait)
    window.resize(800, 560)
    wait(lambda: not window.journal_dock.isVisible())
    assert not window.legend_button.isChecked()
    assert window.view.height() >= 160
    controls = window.controls
    speed_origin = controls.speed.mapTo(controls, QPoint())
    assert controls.pause.geometry().right() < speed_origin.x() < controls.step.x()
    assert controls.report.geometry().right() < controls.width()
    assert window.robot_table.isColumnHidden(4)
    assert not window.robot_table.horizontalScrollBar().isVisible()
    before = window.view._viewport(window.view.snapshot)
    window.view.zoom_by(1.25)
    assert window.view._viewport(window.view.snapshot)[1] > before[1]
    window.view.fit_map()
    assert window.view._viewport(window.view.snapshot) == before
    window.legend_button.click()
    window.legend_button.click()
    window.resize(1500, 850)
    wait(window.journal_dock.isVisible)
    assert not window.robot_table.isColumnHidden(4)
    assert not window.legend_button.isChecked()
    window.journal_dock.close()
    window.resize(800, 560)
    window.resize(1300, 850)
    assert not window.journal_dock.isVisible()


def test_journal_filter_keeps_matching_task_and_clears_on_reset(window, wait):
    load(window, wait)
    log = window.event_log
    log.search.setText("T04")
    assert log.table.rowCount() == 1 and log.table.item(0, 3).text() == "t04"
    log.search.setText("outside-demo")
    assert log.table.rowCount() == 0
    window.controls.reset.click()
    wait(lambda: log.search.text() == "")
    assert log.table.rowCount() >= 8


def test_packaged_scenario_menu_loads_selected_map(window, wait):
    load(window, wait)
    file_menu = window.menuBar().actions()[0].menu()
    library = next(
        action.menu() for action in file_menu.actions() if action.text() == "Готові сценарії"
    )
    categories = [action.menu() for action in library.actions() if action.menu()]
    assert [len(category.actions()) for category in categories[:3]] == [4, 4, 4]
    kit = categories[3]
    assert kit.title() == "Набір для тестування"
    submenus = [action.menu() for action in kit.actions()]
    assert [len(group.actions()) for group in submenus] == [11] * 8

    action = next(action for action in categories[1].actions() if action.text() == "Два мости")
    action.trigger()
    wait(lambda: window.frame.scenario_name == action.text())
    assert window.frame.state == GuiState.READY
    assert window.frame.snapshot.grid.width == 17
    assert window.view.snapshot is window.frame.snapshot
    assert window.task_table.rowCount() == 10

    stress_case = submenus[-1].actions()[-1]
    stress_case.trigger()
    wait(lambda: window.frame.scenario_name == "Заблокований вихід із дока · 11")
    assert window.frame.state == GuiState.READY
    assert window.task_table.rowCount() == 1
