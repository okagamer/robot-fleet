"""GUI-thread bridge: typed commands outward, immutable observations inward."""

from PySide6.QtCore import QObject, Signal, Slot

from robot_fleet.gui.commands import Command
from robot_fleet.gui.models import Failure, Frame
from robot_fleet.gui.worker import SimulationWorker


class Controller(QObject):
    updated = Signal(object)
    failed = Signal(object)
    acknowledged = Signal(object)
    stopped = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.worker = SimulationWorker()
        self.latest: Frame | None = None
        self.stopping = False
        self.worker.frame_ready.connect(self._receive)
        self.worker.failed.connect(self.failed.emit)
        self.worker.acknowledged.connect(self.acknowledged.emit)
        self.worker.finished.connect(self.stopped.emit)
        self.worker.start()

    @Slot(object)
    def _receive(self, frame: Frame) -> None:
        self.worker.frame_received()
        if self.stopping:
            return
        if self.latest is None or frame.sequence > self.latest.sequence:
            self.latest = frame
            self.updated.emit(frame)

    def submit(self, command: Command) -> None:
        try:
            if self.stopping or not self.worker.isRunning():
                raise ValueError("Worker stopped; close and reopen the application")
            self.worker.submit(command)
        except ValueError as error:
            self.failed.emit(Failure(str(error), "", False))

    def shutdown(self) -> None:
        self.stopping = True
        self.worker.request_shutdown()
