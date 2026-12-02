"""One QThread owns one asyncio loop. Qt's main thread never runs simulation work."""

import asyncio
import logging
import queue
import threading
import time
import traceback

from PySide6.QtCore import QThread, Signal

from robot_fleet.gui.commands import Command
from robot_fleet.gui.models import Failure, GuiState
from robot_fleet.gui.service import SimulationService

logger = logging.getLogger(__name__)


class SimulationWorker(QThread):
    frame_ready = Signal(object)
    failed = Signal(object)
    acknowledged = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("fleet-simulation")
        self._queue: queue.Queue[Command] = queue.Queue(maxsize=256)
        self._stop = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._frame_pending = threading.Event()
        self.render_interval = 1 / 25

    def submit(self, command: Command) -> None:
        if self._stop.is_set():
            raise ValueError("Simulation worker is stopping")
        try:
            self._queue.put_nowait(command)
        except queue.Full as error:
            raise ValueError("Command queue is full; wait for the worker") from error
        self._notify()

    def _notify(self) -> None:
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass  # Loop finished between is_closed and notification; stop owns cleanup.

    def request_shutdown(self) -> None:
        self._stop.set()
        self._notify()

    def frame_received(self) -> None:
        """Delivery acknowledgement bounds outstanding ordinary Qt frames to one."""
        self._frame_pending.clear()
        self._notify()

    def run(self) -> None:
        try:
            asyncio.run(self._drive())
        except Exception as error:
            self._report(error, fatal=True)
        finally:
            self._loop = None
            self._wake = None

    def _report(self, error: Exception, *, fatal: bool = False) -> None:
        detail = traceback.format_exc()
        logger.error("GUI worker error: %s\n%s", error, detail)
        self.failed.emit(Failure(str(error), detail, fatal))

    async def _drive(self) -> None:
        service = SimulationService()
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        next_tick = time.monotonic()
        next_render = next_tick
        dirty = True
        try:
            while not self._stop.is_set():
                self._wake.clear()
                # Bounded command batch: no starvation by an unbounded producer.
                for _ in range(32):
                    try:
                        command = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        await service.apply(command)
                    except (ValueError, OSError) as error:
                        self._report(error)
                        self.acknowledged.emit((command, False))
                    except Exception as error:
                        service.state = GuiState.ERROR
                        self._report(error, fatal=True)
                        self.acknowledged.emit((command, False))
                    else:
                        self.acknowledged.emit((command, True))
                    finally:
                        self._queue.task_done()
                    dirty = True
                    next_tick = time.monotonic()
                now = time.monotonic()
                if service.state == GuiState.RUNNING and now >= next_tick:
                    started = now
                    try:
                        await service.advance()
                    except Exception as error:
                        service.state = GuiState.ERROR
                        if service.engine is not None:
                            service.engine.pause()
                        self._report(error, fatal=True)
                    assert service.engine is not None
                    # No catch-up burst when CPU is slow; virtual dt remains unchanged.
                    next_tick = max(
                        time.monotonic(), started + service.engine.clock.wall_tick_duration
                    )
                    dirty = True
                now = time.monotonic()
                if dirty and not self._frame_pending.is_set() and now >= next_render:
                    self._frame_pending.set()
                    self.frame_ready.emit(service.frame())
                    dirty = False
                    # Skip elapsed slots instead of issuing a burst of stale frames.
                    slots = int((now - next_render) / self.render_interval) + 1
                    next_render += slots * self.render_interval
                timeout = self.render_interval
                if dirty and not self._frame_pending.is_set():
                    timeout = max(0.001, next_render - time.monotonic())
                if service.state == GuiState.RUNNING:
                    timeout = min(timeout, max(0.001, next_tick - time.monotonic()))
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=timeout)
                except TimeoutError:
                    pass
        finally:
            await service.close()
