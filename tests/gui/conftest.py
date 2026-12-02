import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session")
def qapp():
    qt = pytest.importorskip("PySide6.QtWidgets")
    app = qt.QApplication.instance() or qt.QApplication([])
    from robot_fleet.gui.app import configure_application

    configure_application(app)
    app.setQuitOnLastWindowClosed(False)
    return app


@pytest.fixture
def wait(qapp):
    from PySide6.QtTest import QTest

    def until(predicate, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            qapp.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        raise AssertionError("Qt condition did not become true before timeout")

    return until


@pytest.fixture
def window(qapp, wait):
    from robot_fleet.gui.main_window import MainWindow

    win = MainWindow()
    win.show()
    yield win
    win.close()
    wait(lambda: not win.controller.worker.isRunning())
    qapp.processEvents()
    win.deleteLater()
    qapp.processEvents()
