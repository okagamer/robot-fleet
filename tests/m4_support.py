from dataclasses import replace

from robot_fleet.models import AuctionConfig, Robot, SimulationConfig
from robot_fleet.models.motion import ChargingConfig, MotionConfig
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.scenarios import Scenario


def config(*, charging=False, **kwargs):
    base = SimulationConfig(
        robot_speed=2,
        auction=AuctionConfig(
            bid_window=0.3, grant_timeout=0.5, lease_duration=6, renewal_margin=2, retry_delay=0.1
        ),
        motion=MotionConfig(
            enabled=True,
            replan_after_wait_ticks=5,
            deadlock_after_ticks=10,
            blocked_after_ticks=60,
            aging_interval_ticks=3,
        ),
        charging=ChargingConfig(enabled=charging),
    )
    return replace(base, **kwargs)


def corridor():
    free = {(x, 2) for x in range(9)} | {(2, 1), (6, 3)}
    return GridMap(
        9, 5, frozenset((x, y) for x in range(9) for y in range(5) if (x, y) not in free)
    )


def scene(*, robots=None, tasks=(), grid=None, settings=None, actions=(), stations=()):
    return Scenario(
        "m4-test",
        grid or GridMap(9, 5),
        settings or config(),
        robots if robots is not None else (Robot("a", (0, 0)), Robot("b", (8, 4))),
        tasks,
        actions,
        stations,
    )
