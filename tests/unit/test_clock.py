import pytest

from robot_fleet.simulation import VirtualClock


@pytest.mark.parametrize(
    "fields",
    [
        {"tick_duration": 0},
        {"tick_duration": -0.1},
        {"tick_duration": float("nan")},
        {"speed": 0},
        {"speed": -1},
        {"speed": float("inf")},
        {"speed": True},
    ],
)
def test_invalid_clock_settings(fields):
    with pytest.raises(ValueError):
        VirtualClock(**fields)


def test_clock_start_pause_resume_reset():
    clock = VirtualClock(0.1, speed=2)
    assert clock.time == 0 and clock.ticks == 0 and not clock.running
    assert clock.advance(20) == 0
    clock.start()
    assert clock.advance(3) == 0.3
    assert clock.ticks == 3
    clock.start()  # Idempotent, not a reset.
    clock.pause()
    assert clock.advance(100) == 0.3
    clock.start()
    assert clock.advance(2) == 0.5
    clock.set_speed(10)
    assert clock.wall_tick_duration == 0.01
    clock.reset()
    assert clock.time == 0 and clock.ticks == 0 and not clock.running
    assert clock.speed == 2
    assert clock.advance() == 0


def test_no_accumulated_clock_drift():
    clock = VirtualClock(0.1)
    clock.start()
    for _ in range(10_000):
        clock.advance()
    assert clock.time == 1000.0
    assert clock.advance(0) == 1000.0


@pytest.mark.parametrize("speed", [0.1, 1, 5, 100])
def test_speed_does_not_affect_simulation_time(speed):
    clock = VirtualClock()
    clock.set_speed(speed)
    clock.start()
    assert clock.advance(123) == 12.3
    assert clock.tick_duration == 0.1
    assert clock.wall_tick_duration == 0.1 / speed


@pytest.mark.parametrize("ticks", [-1, 0.5, True, "1"])
def test_invalid_tick_counts_even_when_paused(ticks):
    with pytest.raises(ValueError):
        VirtualClock().advance(ticks)


@pytest.mark.parametrize("speed", [0, -1, float("nan"), float("inf"), True])
def test_invalid_speed_updates_leave_clock_unchanged(speed):
    clock = VirtualClock(speed=2)
    with pytest.raises(ValueError):
        clock.set_speed(speed)
    assert clock.speed == 2
