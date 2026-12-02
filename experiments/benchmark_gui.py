"""Measure delivered Qt frames and visible Pause/Resume latency for a 20-robot fleet."""

import argparse
import json
import time
from dataclasses import replace
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from PySide6 import __version__ as qt_binding_version
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from robot_fleet.gui.app import configure_application
from robot_fleet.gui.main_window import MainWindow
from robot_fleet.gui.models import GuiState
from robot_fleet.simulation.scenarios import load_scenario, save_scenario


def wait_until(predicate, timeout=10):
    """Pump a native event loop while the simulation owns its separate thread."""
    if predicate():
        return
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(2)
    poll.timeout.connect(lambda: loop.quit() if predicate() else None)
    deadline = QTimer()
    deadline.setSingleShot(True)
    deadline.timeout.connect(loop.quit)
    deadline.start(timeout * 1000)
    poll.start()
    loop.exec()
    if not predicate():
        raise RuntimeError("Timed out waiting for a GUI state change")


def measure(seconds):
    source = load_scenario(
        Path(__file__).resolve().parents[1] / "examples/scenarios/m7/fleet-20.json"
    )
    # Use the normal desktop tick, with 5x pacing to offer more than 20 ticks/s.
    scenario = replace(source, config=replace(source.config, tick_duration=0.1))
    app = QApplication([])
    configure_application(app)
    window = MainWindow()
    stamps = []

    def observe(frame):
        if frame.state == GuiState.RUNNING:
            stamps.append(time.perf_counter())

    with TemporaryDirectory() as temp:
        path = Path(temp) / "benchmark.json"
        save_scenario(scenario, path)
        try:
            window.show()
            window.load_scenario(path)
            wait_until(lambda: window.frame is not None and window.frame.state == GuiState.READY)
            window.controls.speed.setCurrentIndex(window.controls.speed.findData(5.0))
            wait_until(lambda: window.frame.speed == 5.0)
            window.controls.start.click()
            wait_until(lambda: window.frame.snapshot.ticks >= 5)
            window.controller.updated.connect(observe)
            start = time.perf_counter()
            wait_until(lambda: time.perf_counter() - start >= seconds, timeout=seconds + 5)
            elapsed = time.perf_counter() - start
            window.controller.updated.disconnect(observe)
            samples = []
            for _ in range(10):
                for button, expected in (
                    (window.controls.pause, GuiState.PAUSED),
                    (window.controls.start, GuiState.RUNNING),
                ):
                    begin = time.perf_counter()
                    button.click()
                    wait_until(lambda state=expected: window.frame.state == state)
                    samples.append(1000 * (time.perf_counter() - begin))
            return {
                "qt_platform": app.platformName(),
                "pyside6_version": qt_binding_version,
                "scenario": source.name,
                "robots": len(source.robots),
                "tick_seconds": scenario.config.tick_duration,
                "speed": 5,
                "wall_seconds": elapsed,
                "updates": len(stamps),
                "updates_per_second": len(stamps) / elapsed,
                "feedback_ms": samples,
                "feedback_median_ms": median(samples),
                "feedback_max_ms": max(samples),
            }
        finally:
            window.close()
            wait_until(lambda: not window.controller.worker.isRunning())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=10)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    print(json.dumps(measure(args.seconds), indent=2))
