"""Explicit virtual time, independent of asyncio and wall-clock pacing."""

from fractions import Fraction

from robot_fleet.models.validation import integer, number


class VirtualClock:
    """Advance only when running; pause freezes all future simulation timers.

    An integer tick counter and rational tick size avoid accumulated float drift.
    Public timestamps are floats in seconds. Speed only sets wall pacing; the
    engine owns delivery deadlines and actor scheduling; headless runs never sleep.
    """

    def __init__(self, tick_duration: float = 0.1, speed: float = 1.0) -> None:
        number("tick_duration", tick_duration, positive=True)
        number("speed", speed, positive=True)
        self._tick_size = Fraction(str(tick_duration))
        self._initial_speed = speed
        self._speed = speed
        self._ticks = 0
        self._time = 0.0
        self._running = False

    @property
    def ticks(self) -> int:
        return self._ticks

    @property
    def time(self) -> float:
        return self._time

    @property
    def tick_duration(self) -> float:
        return float(self._tick_size)

    @property
    def running(self) -> bool:
        return self._running

    @property
    def speed(self) -> float:
        return self._speed

    @property
    def wall_tick_duration(self) -> float:
        return self.tick_duration / self._speed

    def set_speed(self, speed: float) -> None:
        number("speed", speed, positive=True)
        self._speed = speed

    def start(self) -> None:
        self._running = True

    def pause(self) -> None:
        self._running = False

    def advance(self, ticks: int = 1) -> float:
        """Advance a whole number of ticks; a paused clock is a no-op."""
        integer("ticks", ticks)
        if self._running:
            self._ticks += ticks
            self._time = float(self._ticks * self._tick_size)
        return self.time

    def reset(self) -> None:
        """Return to time zero, paused, with the initial pacing speed."""
        self._ticks = 0
        self._time = 0.0
        self._running = False
        self._speed = self._initial_speed
