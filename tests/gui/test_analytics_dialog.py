import json

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QFileDialog

from robot_fleet.gui import analytics_dialog
from robot_fleet.gui.commands import Command, CommandKind
from robot_fleet.gui.models import GuiState

pytestmark = pytest.mark.gui

MODEL = "qwen3.5:9b"
MODEL_ENTRY = {"name": MODEL, "size": 12345, "digest": "test-digest"}


@pytest.fixture
def run_report(window, wait, monkeypatch):
    calls = []
    state = {"mode": "ok"}

    def request(http, path, payload):
        calls.append((path, payload))
        if state["mode"] == "unavailable":
            QTimer.singleShot(0, lambda: http.failed.emit("Локальна Ollama недоступна."))
            return
        if path.endswith("version"):
            data = {"version": "test-runtime"}
        elif path.endswith("tags"):
            data = {"models": [] if state["mode"] == "missing" else [MODEL_ENTRY]}
        elif path.endswith("show"):
            data = {"capabilities": ["completion", "thinking"]}
        else:
            if state["mode"] == "wait":
                return
            prompt = json.loads(payload["messages"][1]["content"])
            items = [{"id": c["id"], "refs": c["refs"]} for c in prompt["твердження"][:2]]
            if state["mode"] == "bad_refs":
                items[0]["refs"] = ["elapsed"]
            content = "invalid" if state["mode"] == "bad" else json.dumps({"items": items})
            data = {"model": MODEL, "done": True, "message": {"content": content}}
        QTimer.singleShot(0, lambda: http.result.emit(data))

    monkeypatch.setattr(analytics_dialog.OllamaHttp, "request", request)
    window.load_demo()
    wait(lambda: window.frame and window.frame.state == GuiState.READY)
    assert not window.controls.report.isEnabled()
    window.send(Command(CommandKind.SPEED, speed=10))
    window.send(Command(CommandKind.START))
    wait(window.controls.report.isEnabled, timeout=12)

    def open_dialog(mode):
        state["mode"] = mode
        window.controls.report.click()
        return window._analytics_dialog

    return open_dialog, state, calls


@pytest.mark.parametrize("mode", ["unavailable", "missing"])
def test_statistics_when_ollama_or_model_unavailable(run_report, wait, mode):
    open_dialog, _, calls = run_report
    dialog = open_dialog(mode)
    wait(lambda: "доступний для перегляду" in dialog.status.text())
    assert not dialog.generate.isEnabled() and dialog.report.generation is None
    assert "/api/chat" not in [path for path, _ in calls]
    assert "Завдань виконано" in dialog.viewer.toPlainText()


def test_verified_generation_and_exports(run_report, wait, tmp_path, monkeypatch):
    open_dialog, state, calls = run_report
    dialog = open_dialog("ok")
    wait(dialog.generate.isEnabled)
    dialog.generate.click()
    wait(lambda: dialog.report.generation is not None)
    assert dialog.report.generation.model.digest == "test-digest"
    assert dialog.report.generation.runtime == "test-runtime"
    assert dialog.report.generation.seconds >= 0
    assert calls[-1][1]["think"] is False
    for extension in ("md", "html"):
        path = tmp_path / f"report.{extension}"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *args, target=path: (str(target), "")
        )
        dialog.save(extension)
        assert "test-digest" in path.read_text()

    target = tmp_path / "аналітичний звіт"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), ""))
    dialog.save("pdf")
    path = target.with_suffix(".pdf")
    document = QPdfDocument(dialog)
    assert document.load(str(path)) == QPdfDocument.Error.None_
    assert document.pageCount() > 1
    assert document.pagePointSize(0).toTuple() == (595.0, 842.0)
    pages = [document.getAllText(i).text() for i in range(document.pageCount())]
    assert "Аналітичний звіт симуляції" in pages[0]
    assert "test-digest" in pages[0]
    assert "Тактів симуляції" not in "".join(pages)
    assert "Завдань очікує призначення" not in "".join(pages)
    assert "Перепризначень завдань не зафіксовано." in "".join(pages)
    document_text = "".join(pages)
    assert "44,701 %" in document_text and "22,1 с" in document_text
    assert "в. п." not in document_text and "робото-с" not in document_text
    assert "Рекомендації" in pages[-1]
    assert f"Сторінка {len(pages)}" in pages[-1]
    document.close()

    state["mode"] = "bad"
    dialog.generate.click()
    wait(lambda: "Помилка синтаксису JSON" in dialog.status.text())
    assert dialog.report.generation is None and dialog.generate.isEnabled()

    state["mode"] = "bad_refs"
    dialog.generate.click()
    wait(lambda: "некоректне посилання на факти" in dialog.status.text())
    assert dialog.report.generation is None


def test_timeout_cancel_and_simulation_while_request_pending(run_report, window, wait, monkeypatch):
    open_dialog, _, calls = run_report
    dialog = open_dialog("wait")
    wait(dialog.generate.isEnabled)
    dialog.generate.click()
    wait(lambda: calls[-1][0] == "/api/chat")
    window.send(Command(CommandKind.RESET))
    wait(lambda: window.frame.state == GuiState.READY)
    assert dialog.progress.isVisible()
    window.send(Command(CommandKind.START))
    wait(lambda: window.frame.snapshot.ticks > 1)
    dialog.cancel_button.click()
    assert "скасовано" in dialog.status.text() and not dialog.timer.isActive()

    monkeypatch.setattr(analytics_dialog, "GENERATION_MS", 60)
    dialog.generate.click()
    wait(lambda: "Перевищено" in dialog.status.text())
    assert dialog.report.generation is None

    monkeypatch.setattr(analytics_dialog, "GENERATION_MS", 180_000)
    dialog.generate.click()
    wait(dialog.progress.isVisible)
    window.close()
    assert window._analytics_dialog is None
