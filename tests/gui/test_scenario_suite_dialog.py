import json

import pytest

from robot_fleet.gui.models import GuiState

pytestmark = pytest.mark.gui


def open_from_menu(window):
    file_menu = window.menuBar().actions()[0].menu()
    next(
        action for action in file_menu.actions() if action.text() == "Запустити набір сценаріїв…"
    ).trigger()
    return window._suite_dialog


def test_suite_dialog_produces_report_while_desktop_still_steps(window, wait, tmp_path):
    window.load_demo()
    wait(lambda: window.frame and window.frame.state == GuiState.READY)
    dialog = open_from_menu(window)
    dialog.folder.setText(str(tmp_path))
    dialog.group.setCurrentIndex(dialog.group.findData("logistics"))
    dialog.start.click()
    assert dialog.is_running()
    window.controls.step.click()
    wait(lambda: window.frame.snapshot.ticks == 1)
    wait(lambda: dialog.table.rowCount() == 4 and dialog.map.snapshot is not None)
    assert all(row.state == "RUNNING" for row in dialog._rows.values())
    first = dialog.map.snapshot.run_id
    dialog.table.setCurrentCell(2, 0)
    wait(lambda: dialog.map.snapshot is not None and dialog.map.snapshot.run_id != first)
    wait(lambda: dialog.map.snapshot.ticks > 0)
    wait(dialog.report.isEnabled, timeout=20)
    result = json.loads((dialog.destination / "suite.json").read_text())
    assert result["matched"] == result["scenarios"] == 4
    assert dialog.bar.value() == 100
    assert (dialog.destination / "report.html").is_file()


def test_closing_dialog_cancels_active_process_without_publishing(window, wait, tmp_path):
    dialog = open_from_menu(window)
    dialog.folder.setText(str(tmp_path))
    dialog.start.click()
    wait(
        lambda: (
            dialog.table.rowCount() == 100
            and sum(row.state == "RUNNING" for row in dialog._rows.values()) == 100
        ),
        timeout=15,
    )
    assert dialog.bar.value() == 0
    path = dialog.destination
    dialog.close()
    wait(lambda: window._suite_dialog is None)
    assert not path.exists()
    assert not list(tmp_path.iterdir())
