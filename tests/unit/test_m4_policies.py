from dataclasses import replace

import pytest

from robot_fleet.models import ChargingConfig, ChargingStation, MotionConfig, Task
from robot_fleet.navigation.charging import (
    ChargerLedger,
    StationView,
    choose_charger,
    task_energy_safe,
)
from robot_fleet.navigation.deadlock import DeadlockDetector
from robot_fleet.navigation.grid import GridMap
from tests.m4_support import config


@pytest.mark.parametrize(
    "edges,expected",
    [
        ({"a": "b", "b": "a"}, (("a", "b"),)),
        ({"a": "b", "b": "c", "c": "a"}, (("a", "b", "c"),)),
        ({"a": "b", "b": "c"}, ()),
        ({"a": "b", "b": "a", "c": "a"}, (("a", "b"),)),
    ],
)
def test_wait_for_cycle_detection(edges, expected):
    assert DeadlockDetector.cycles(edges) == expected


def test_persistent_not_short_cycles_and_resolution_are_counted_once():
    detector = DeadlockDetector(3)
    edges = {"a": "b", "b": "a"}
    assert not detector.update(1, edges).detected
    assert not detector.update(2, {}).detected
    for tick in (3, 4):
        assert not detector.update(tick, edges).detected
    update = detector.update(5, edges)
    assert update.detected == (("a", "b"),) and update.recovery == update.detected
    assert not detector.update(6, edges).detected
    assert detector.update(7, {}).resolved == (("a", "b"),)
    assert not detector.update(8, {}).resolved
    with pytest.raises(ValueError):
        detector.update(8, {})


def test_idle_blockers_can_be_notified_to_yield_without_fake_cycle():
    detector = DeadlockDetector(2)
    assert not detector.update(1, {"a": "b"}, frozenset({"b"})).detected
    assert detector.update(2, {"a": "b"}, frozenset({"b"})).detected == (("a", "b"),)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"enabled": 1},
        {"deadlock_after_ticks": 0},
        {"blocked_after_ticks": 1},
        {"aging_interval_ticks": False},
        {"max_substeps": 0},
        {"replan_after_wait_ticks": -1},
    ],
)
def test_invalid_motion_configuration(kwargs):
    with pytest.raises(ValueError):
        MotionConfig(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"enabled": 1},
        {"minimum_bid_battery": -1},
        {"charge_seek_threshold": 101},
        {"critical_battery_threshold": 30},
        {"resume_work_threshold": 20},
        {"queue_penalty": float("nan")},
        {"occupancy_penalty": -1},
    ],
)
def test_invalid_charging_configuration(kwargs):
    with pytest.raises(ValueError):
        ChargingConfig(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"station_id": ""},
        {"capacity": 0},
        {"capacity": 2},
        {"charging_rate": 0},
        {"charging_rate": float("inf")},
        {"slots": ((1, 0), (1, 0))},
    ],
)
def test_invalid_station_fields(kwargs):
    fields = {"station_id": "dock", "position": (1, 0), **kwargs}
    with pytest.raises(ValueError):
        ChargingStation(**fields)


def test_local_charger_selection_nearest_ties_and_queue_cost():
    grid = GridMap(7, 2, chargers=frozenset({(0, 0), (6, 0)}))
    left = ChargingStation("a", (0, 0))
    right = ChargingStation("b", (6, 0))
    settings = config(charging=True)
    assert (
        choose_charger(
            grid, (3, 0), 80, (StationView(right), StationView(left)), settings
        ).station_id
        == "a"
    )
    assert (
        choose_charger(
            grid, (5, 0), 80, (StationView(left), StationView(right)), settings
        ).station_id
        == "b"
    )
    busy = StationView(right, (("owner", (6, 0)),), ("q1", "q2"))
    assert choose_charger(grid, (5, 0), 80, (StationView(left), busy), settings).station_id == "a"
    assert choose_charger(grid, (3, 0), 0, (StationView(left),), settings) is None


def test_task_budget_includes_return_and_reserve():
    grid = GridMap(10, 1, chargers=frozenset({(0, 0)}))
    stations = (ChargingStation("dock", (0, 0)),)
    task = Task("job", (9, 0), service_duration=5)
    settings = config(charging=True)
    assert task_energy_safe(grid, (8, 0), 100, task, stations, settings)
    assert not task_energy_safe(grid, (8, 0), 17, task, stations, settings)
    assert not task_energy_safe(grid, (8, 0), 100, task, (), settings)
    separated = replace(grid, obstacles=frozenset({(4, 0)}))
    assert not task_energy_safe(separated, (8, 0), 100, task, stations, settings)


def test_capacity_fifo_release_and_multi_slot_stations():
    station = ChargingStation("dock", (1, 0), capacity=2, slots=((1, 0), (2, 0)))
    ledger = ChargerLedger((station,))
    positions = {"a": (0, 0), "b": (3, 0), "c": (4, 0)}
    assert ledger.request("b", "dock", (1, 0))
    assert ledger.request("a", "dock", (1, 0))
    assert not ledger.request("a", "dock", (1, 0))
    ledger.request("c", "dock", (2, 0))
    assert ledger.allocate(positions) == ("b", "c")
    assert len(ledger.reservations) == 2
    assert ledger.views()[0].queue == ("a",)
    assert ledger.release("b")
    assert ledger.allocate(positions) == ("a",)
    assert not ledger.release("missing")


def test_stationary_body_blocks_a_charger_even_when_claim_is_released():
    ledger = ChargerLedger((ChargingStation("dock", (0, 0)),))
    ledger.request("a", "dock", (0, 0))
    assert not ledger.allocate({"a": (1, 0), "failed": (0, 0)})
    assert ledger.allocate({"a": (1, 0)}) == ("a",)
