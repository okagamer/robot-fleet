"""Agent-local routing, waiting, yielding and battery/charger behavior."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from robot_fleet.models import RobotState, Task
from robot_fleet.models.events import EventKind
from robot_fleet.models.validation import Cell
from robot_fleet.navigation import astar
from robot_fleet.navigation.charging import StationView, choose_charger, task_energy_safe
from robot_fleet.navigation.grid import GridMap
from robot_fleet.navigation.reservations import MovementIntent, MoveRejection

if TYPE_CHECKING:
    from robot_fleet.agents.robot_agent import RobotAgent


MAINTENANCE_SECONDS = 5


type Purpose = Literal["task", "charge", "yield", "park"]


@dataclass(frozen=True, slots=True)
class MobilitySnapshot:
    purpose: str | None
    path_version: int
    consecutive_wait_ticks: int
    total_wait_time: float
    blocking_robot: str | None
    blocked_cell: Cell | None
    waiting_reason: str | None
    station_id: str | None
    removed: bool
    maintenance_remaining: float | None = None


class Mobility:
    def __init__(self, agent: RobotAgent) -> None:
        self.agent = agent
        self.mode: Purpose | None = None
        self.goal: Cell | None = None
        self.version = 0
        self.wait_ticks = 0
        self.total_wait = 0.0
        self.blocker: str | None = None
        self.blocked_cell: Cell | None = None
        self.reason: str | None = None
        self.station_id: str | None = None
        self.slot: Cell | None = None
        self.removed = False
        self.maintenance_remaining: Fraction | None = None
        self._maintenance_start_tick: int | None = None
        self.unavailable_slots: frozenset[Cell] = frozenset()
        self.positions: Mapping[str, Cell] = MappingProxyType({})
        self.stations: tuple[StationView, ...] = ()
        self._last_wait_tick = -1
        self._last_replan_tick = -1
        self._hold_until = 0
        self._resume: Purpose | None = None
        self._low = False
        self._critical = False
        self._unsafe_reported = False
        self._seek_requested = False
        self._exit_pending = False

    def snapshot(self) -> MobilitySnapshot:
        return MobilitySnapshot(
            self.mode,
            self.version,
            self.wait_ticks,
            self.total_wait,
            self.blocker,
            self.blocked_cell,
            self.reason,
            self.station_id,
            self.removed,
            None if self.maintenance_remaining is None else float(self.maintenance_remaining),
        )

    @property
    def charging_enabled(self) -> bool:
        return self.agent.config.charging.enabled

    @property
    def charge_request(self) -> tuple[str, Cell] | None:
        if (
            self.mode == "charge"
            and self.station_id is not None
            and self.slot is not None
            and self.agent.robot.state not in {RobotState.FAILED, RobotState.OFFLINE}
            and not self.removed
        ):
            return self.station_id, self.slot
        return None

    def _has_charge_slot(self) -> bool:
        return any(
            view.station.station_id == self.station_id
            and (self.agent.robot.id, self.slot) in view.reservations
            for view in self.stations
        )

    def observe(
        self,
        positions: dict[str, Cell],
        stations: tuple[StationView, ...],
        unavailable_slots: frozenset[Cell] = frozenset(),
    ) -> None:
        self.positions = MappingProxyType(positions)
        self.stations = stations
        self.unavailable_slots = unavailable_slots

    def can_bid(self, task: Task) -> bool:
        a = self.agent
        if self.maintenance_remaining is not None or self.removed or self.mode is not None:
            return False
        if not self.charging_enabled:
            return True
        if a.robot.battery < max(
            a.config.charging.minimum_bid_battery, a.config.charging.charge_seek_threshold
        ):
            return False
        assert a._grid is not None
        return task_energy_safe(
            a._grid,
            a.robot.position,
            a.robot.battery,
            task,
            tuple(view.station for view in self.stations),
            a.config,
        )

    def _emit(self, kind: EventKind, reason: str | None = None) -> None:
        self.agent.journal.emit(
            kind,
            self.agent.robot.id,
            self.agent.robot.current_task,
            () if reason is None else (("reason", reason),),
        )

    def request_maintenance(self) -> None:
        a = self.agent
        if self.removed or a.robot.state in {RobotState.FAILED, RobotState.OFFLINE}:
            raise ValueError(
                "Для повернення на станцію робот має бути справним на ходу й на зв’язку."
            )
        if self.maintenance_remaining is not None:
            return
        self.maintenance_remaining = Fraction(MAINTENANCE_SECONDS)
        self._emit(EventKind.MAINTENANCE_REQUESTED)
        if self.mode != "charge":
            # Stop the old route immediately, including inputs between prepare and execute.
            # The actor releases any valid certificate on its next protocol turn.
            self.suspend()
            a._idle()
        elif a.robot.state == RobotState.CHARGING:
            self._start_maintenance()

    def _start_maintenance(self) -> None:
        self._maintenance_start_tick = self.agent.clock.ticks
        self._emit(EventKind.MAINTENANCE_STARTED)

    def suspend(self) -> None:
        self._maintenance_start_tick = None
        self.mode = self.goal = self.station_id = self.slot = None
        self._resume = None
        self._seek_requested = False
        self._exit_pending = False
        self.version += 1
        self._end_wait()

    def reset_task(self) -> None:
        if self.mode in {"task", "yield"}:
            self.mode = None
            self.goal = None
            self.version += 1
            self._end_wait()

    def _end_wait(self) -> None:
        if self.reason is not None:
            self._emit(EventKind.ROBOT_WAIT_ENDED, self.reason)
        self.wait_ticks = 0
        self.blocker = None
        self.blocked_cell = None
        self.reason = None

    def _wait(
        self,
        reason: str,
        blocker: str | None = None,
        target: Cell | None = None,
        *,
        count: bool = False,
    ) -> None:
        if self.reason is None:
            self._emit(EventKind.ROBOT_WAIT_STARTED, reason)
        self.reason, self.blocker, self.blocked_cell = reason, blocker, target
        if self.agent.robot.state not in {
            RobotState.FAILED,
            RobotState.OFFLINE,
            RobotState.CHARGING,
        }:
            self.agent._state(RobotState.WAITING)
        if count and self._last_wait_tick != self.agent.clock.ticks:
            self._last_wait_tick = self.agent.clock.ticks
            self.wait_ticks += 1
            dt = self.agent.config.tick_duration
            self.total_wait += dt
            self.agent.journal.emit(
                EventKind.WAIT_INTERVAL,
                self.agent.robot.id,
                details=(("duration", dt), ("reason", reason)),
            )

    def _occupied(self) -> frozenset[Cell]:
        return frozenset(
            pos for robot, pos in self.positions.items() if robot != self.agent.robot.id
        )

    async def plan(
        self, grid: GridMap, goal: Cell, purpose: Purpose, *, temporary: bool = False
    ) -> bool:
        a = self.agent
        path = (
            astar(
                grid, a.robot.position, goal, blocked=self._occupied() if temporary else frozenset()
            )
            if grid.is_walkable(goal)
            else None
        )
        if path is None:
            if self.mode is not None:
                self._emit(EventKind.REPLAN_FAILED, "robot conflict" if temporary else "goal/map")
            return False
        kind = EventKind.ROUTE_PLANNED if self.mode is None else EventKind.ROUTE_REPLANNED
        self._end_wait()
        self.mode, self.goal = purpose, goal
        self.version += 1
        a._route_revision = grid.revision
        a.robot = replace(a.robot, route=path[1:], velocity=(0, 0))
        a.ownership.robot = a.robot
        a._movement_credit = Fraction(0)
        a.journal.emit(
            kind,
            a.robot.id,
            a.robot.current_task,
            (
                ("distance", len(path) - 1),
                ("path_version", self.version),
                ("reason", "robot conflict" if temporary else "goal/map"),
            ),
        )
        if a.robot.route:
            a._state(RobotState.MOVING)
        else:
            await self.arrived(grid)
        return True

    async def plan_task(self, grid: GridMap) -> None:
        a = self.agent
        assert a.robot.current_task is not None
        if not await self.plan(grid, a.tasks[a.robot.current_task].position, "task"):
            self._emit(EventKind.ROUTE_UNREACHABLE)
            await a._release("unreachable")

    async def prepare(self, grid: GridMap) -> None:
        a = self.agent
        if self.removed or a.robot.state in {RobotState.FAILED, RobotState.OFFLINE}:
            return
        cfg = a.config.charging
        if self.maintenance_remaining is not None:
            # An award for a bid sent before the fault can still arrive later.
            for task in a.tasks:
                if a.ownership.owns(task):
                    await a.ownership.release(task)
                    a.journal.emit(
                        EventKind.TASK_RELEASED, a.robot.id, task, (("reason", "maintenance"),)
                    )
        if self.charging_enabled:
            if a.robot.battery < cfg.charge_seek_threshold and not self._low:
                self._low = True
                self._emit(EventKind.BATTERY_LOW)
            if a.robot.battery <= cfg.critical_battery_threshold and not self._critical:
                self._critical = True
                self._emit(EventKind.BATTERY_CRITICAL)
            if a.robot.battery >= cfg.resume_work_threshold:
                self._low = self._critical = False
            task_id = a.robot.current_task
            if task_id is not None and a.ownership.owns(task_id):
                remaining = max(0.0, a.tasks[task_id].service_duration - float(a._service_elapsed))
                if not task_energy_safe(
                    grid,
                    a.robot.position,
                    a.robot.battery,
                    a.tasks[task_id],
                    tuple(view.station for view in self.stations),
                    a.config,
                    remaining_service=remaining,
                ):
                    self._emit(EventKind.ENERGY_ROUTE_UNSAFE, "task/return reserve")
                    self._seek_requested = True
                    await a._release("low battery")
            if (
                a.robot.current_task is None
                and (
                    self.maintenance_remaining is not None
                    or a.robot.battery < cfg.charge_seek_threshold
                    or self._seek_requested
                )
                and self.mode is None
            ):
                # Release a certificate arriving just before this phase; never ignore it.
                for task in a.tasks:
                    if a.ownership.owns(task):
                        await a.ownership.release(task)
                        a.journal.emit(
                            EventKind.TASK_RELEASED, a.robot.id, task, (("reason", "low battery"),)
                        )
                choice = choose_charger(
                    grid,
                    a.robot.position,
                    a.robot.battery,
                    self.stations,
                    a.config,
                    unavailable_slots=self.unavailable_slots,
                )
                if choice is None:
                    if not self._unsafe_reported:
                        self._emit(
                            EventKind.ENERGY_ROUTE_UNSAFE, "no reachable energy-feasible charger"
                        )
                        self._unsafe_reported = True
                    self._wait("no reachable charger")
                    if a.robot.battery <= cfg.critical_battery_threshold:
                        self._emit(EventKind.ENERGY_FAILURE, "no safe energy route")
                        a.fail()
                    return
                self._unsafe_reported = False
                self.station_id, self.slot = choice.station_id, choice.slot
                self.mode, self.goal = "charge", choice.slot
                a.journal.emit(
                    EventKind.CHARGER_SELECTED,
                    a.robot.id,
                    details=(
                        ("station_id", choice.station_id),
                        ("x", choice.slot[0]),
                        ("y", choice.slot[1]),
                    ),
                )
        if self.mode == "charge":
            if not self._has_charge_slot() or self.slot in self.unavailable_slots:
                choice = choose_charger(
                    grid,
                    a.robot.position,
                    a.robot.battery,
                    self.stations,
                    a.config,
                    unavailable_slots=self.unavailable_slots,
                )
                if choice is not None and (choice.station_id, choice.slot) != (
                    self.station_id,
                    self.slot,
                ):
                    self.station_id, self.slot = choice.station_id, choice.slot
                    self.goal = choice.slot
                    a.robot = replace(a.robot, route=(), velocity=(0, 0))
                    a.ownership.robot = a.robot
                    self._emit(EventKind.CHARGER_SELECTED, "local capacity reselection")
                blocker = next(
                    (
                        robot
                        for robot, position in self.positions.items()
                        if position == self.slot and robot != a.robot.id
                    ),
                    None,
                )
                self._wait("charger queue", blocker, self.slot)
                return
            if a.robot.state == RobotState.CHARGING:
                return
            if not a.robot.route:
                assert self.slot is not None
                if not await self.plan(grid, self.slot, "charge"):
                    self.mode = None
                    self.station_id = self.slot = None
                    self._emit(EventKind.ENERGY_ROUTE_UNSAFE, "charger route blocked")
                    a._idle()
                    return
        if self.mode in {"yield", "park"} and not a.robot.route:
            if self._exit_pending:
                if await self.yield_robot(grid, parking=True):
                    self._exit_pending = False
                else:
                    self._wait("charger exit blocked")
                return
            if a.clock.ticks < self._hold_until:
                self._wait("yield hold")
                return
            if (
                self._resume == "task"
                and a.robot.current_task is not None
                and a.ownership.owns(a.robot.current_task)
            ):
                goal = a.tasks[a.robot.current_task].position
                if not await self.plan(grid, goal, "task", temporary=True):
                    route = astar(grid, a.robot.position, goal) if grid.is_walkable(goal) else None
                    passage_blocker = next(
                        (
                            (robot, position)
                            for position in (route or ())[1:]
                            for robot, occupied in self.positions.items()
                            if robot != a.robot.id and occupied == position
                        ),
                        None,
                    )
                    self._wait(
                        "yield passage",
                        None if passage_blocker is None else passage_blocker[0],
                        None if passage_blocker is None else passage_blocker[1],
                    )
            else:
                self.mode = None
                self.goal = None
                self._resume = None
                self._end_wait()
                a._idle()
        if self.mode is not None and a.robot.route:
            if grid.revision != a._route_revision:
                self._emit(EventKind.ROUTE_INVALIDATED, "map revision")
                assert self.goal is not None
                if not await self.plan(grid, self.goal, self.mode):
                    if self.mode == "task":
                        await a._release("unreachable")
                    else:
                        self.mode = None
                        self.station_id = self.slot = None
                        a._idle()
                    return
            threshold = a.config.motion.replan_after_wait_ticks
            if (
                self.wait_ticks >= threshold
                and self._last_replan_tick != a.clock.ticks
                and self.wait_ticks % threshold == 0
            ):
                self._last_replan_tick = a.clock.ticks
                assert self.goal is not None
                await self.plan(grid, self.goal, self.mode, temporary=True)

    def recovery_key(self) -> tuple[int, int, int, int, str]:
        """Advertise the same priority even while holding in a retreat pocket."""
        a = self.agent
        priority = a.tasks[a.robot.current_task].priority if a.robot.current_task is not None else 0
        emergency = (
            2
            if self.charging_enabled
            and a.robot.battery <= a.config.charging.critical_battery_threshold
            else int(self.mode in {"yield", "park"})
        )
        return (
            -emergency,
            0,
            -(priority + self.wait_ticks // a.config.motion.aging_interval_ticks),
            -self.wait_ticks,
            a.robot.id,
        )

    def authorized(self) -> bool:
        a = self.agent
        if self.removed or a.robot.state in {
            RobotState.FAILED,
            RobotState.OFFLINE,
            RobotState.CHARGING,
        }:
            return False
        if a.robot.current_task is not None:
            return a.ownership.owns(a.robot.current_task)
        if self.mode == "charge":
            return self._has_charge_slot() and self.slot not in self.unavailable_slots
        return self.mode in {"yield", "park"}

    async def execute(self, grid: GridMap) -> None:
        a = self.agent
        if self.removed or a.robot.state in {RobotState.FAILED, RobotState.OFFLINE}:
            return
        if a.robot.state == RobotState.CHARGING:
            station = next(
                view.station for view in self.stations if view.station.station_id == self.station_id
            )
            a.robot = replace(
                a.robot,
                battery=min(
                    100.0, a.robot.battery + station.charging_rate * a.config.tick_duration
                ),
            )
            a.ownership.robot = a.robot
            a.journal.emit(
                EventKind.CHARGING_INTERVAL,
                a.robot.id,
                details=(("duration", a.config.tick_duration),),
            )
            if self.maintenance_remaining is not None:
                if a.clock.ticks == self._maintenance_start_tick:
                    return
                self.maintenance_remaining -= Fraction(str(a.config.tick_duration))
                if self.maintenance_remaining > 0:
                    return
                self.maintenance_remaining = None
                self._emit(EventKind.MAINTENANCE_COMPLETED)
            if a.robot.battery >= a.config.charging.resume_work_threshold:
                self._emit(EventKind.CHARGING_COMPLETED)
                self._seek_requested = False
                self.station_id = self.slot = None
                a._state(RobotState.IDLE)
                self.mode = None
                # Vacate, even if no new task exists. Never camp on a scarce charging slot.
                if not await self.yield_robot(grid, parking=True):
                    self._exit_pending = True
                    self.mode = "park"
                    self._wait("charger exit blocked")
            return
        if not a._consume(a.config.energy.idle_per_second * a.config.tick_duration):
            self._emit(EventKind.ENERGY_FAILURE, "battery depleted")
            return
        if a.robot.current_task is not None and not a.ownership.owns(a.robot.current_task):
            if not a._terminal_requested:
                a._idle()
            return
        if a.robot.state == RobotState.WORKING:
            assert a.robot.current_task is not None
            duration = Fraction(str(a.tasks[a.robot.current_task].service_duration))
            work = min(
                Fraction(str(a.config.tick_duration)),
                max(Fraction(0), duration - a._service_elapsed),
            )
            if a._consume(float(work) * a.config.energy.working_per_second):
                a._service_elapsed += work
            return
        if a.robot.route and self.authorized():
            a._movement_credit += Fraction(str(a.config.robot_speed)) * Fraction(
                str(a.config.tick_duration)
            )
        elif self.reason is not None:
            self._wait(self.reason, self.blocker, self.blocked_cell, count=True)

    def intent(self, substep: int) -> MovementIntent | None:
        a = self.agent
        if not self.authorized() or not a.robot.route or a._movement_credit < 1:
            return None
        if a.robot.battery < a.config.energy.movement_per_cell:
            self._emit(EventKind.ENERGY_FAILURE, "insufficient movement energy")
            a.fail()
            return None
        priority = a.tasks[a.robot.current_task].priority if a.robot.current_task is not None else 0
        emergency = (
            2
            if self.charging_enabled
            and a.robot.battery <= a.config.charging.critical_battery_threshold
            else int(self.mode in {"yield", "park"})
        )
        result = MovementIntent(
            a.robot.id,
            a.robot.position,
            a.robot.route[0],
            self.version,
            priority,
            self.wait_ticks,
            a.clock.time,
            a.clock.ticks,
            substep,
            emergency,
            map_revision=a._route_revision,
        )
        self._emit(EventKind.MOVE_INTENT_CREATED)
        return result

    def commit_pose(self, intent: MovementIntent) -> None:
        """Only called with a committed infrastructure receipt, outside actor update."""
        a = self.agent
        if intent.path_version != self.version or a.robot.route[:1] != (intent.target_cell,):
            raise RuntimeError("stale intent receipt")
        a._state(RobotState.MOVING)
        a.robot = replace(
            a.robot,
            position=intent.target_cell,
            route=a.robot.route[1:],
            velocity=(
                (intent.target_cell[0] - intent.source_cell[0]) * a.config.robot_speed,
                (intent.target_cell[1] - intent.source_cell[1]) * a.config.robot_speed,
            ),
            travelled_distance=a.robot.travelled_distance + 1,
        )
        a.ownership.robot = a.robot
        a._movement_credit -= 1

    async def accepted(self, grid: GridMap, intent: MovementIntent) -> None:
        self._end_wait()
        a = self.agent
        a.journal.emit(
            EventKind.ROBOT_MOVED,
            a.robot.id,
            a.robot.current_task,
            (("x", intent.target_cell[0]), ("y", intent.target_cell[1]), ("distance", 1)),
        )
        if not a._consume(a.config.energy.movement_per_cell):
            self._emit(EventKind.ENERGY_FAILURE, "battery depleted at arrival")
            return
        if not a.robot.route:
            a._movement_credit = Fraction(0)
            await self.arrived(grid)

    def rejected(self, rejection: MoveRejection) -> None:
        self._wait(
            rejection.reason.value,
            rejection.blocking_robot,
            rejection.intent.target_cell,
            count=True,
        )
        # Do not bank a burst of movement while blocked.
        self.agent._movement_credit = min(self.agent._movement_credit, Fraction(1))

    async def arrived(self, grid: GridMap) -> None:
        a = self.agent
        if self.mode == "task":
            self.mode = None
            await a._start_service()
        elif self.mode == "charge":
            if any(
                robot == a.robot.id and slot == a.robot.position
                for view in self.stations
                for robot, slot in view.reservations
            ):
                self._end_wait()
                a._state(RobotState.CHARGING)
                self._emit(EventKind.CHARGING_STARTED)
                if self.maintenance_remaining is not None:
                    self._start_maintenance()
            else:
                self._wait("charger queue")
        elif self.mode in {"yield", "park"}:
            self._hold_until = a.clock.ticks + a.config.motion.yield_hold_ticks
            self._wait("yield hold")

    async def yield_robot(self, grid: GridMap, *, parking: bool = False) -> bool:
        """Choose a free off-corridor pocket locally; never move another robot."""
        a = self.agent
        if self.removed or a.robot.state in {
            RobotState.FAILED,
            RobotState.OFFLINE,
            RobotState.WORKING,
            RobotState.CHARGING,
        }:
            return False
        if (
            self.mode in {"yield", "park"}
            and a.robot.route
            and self.wait_ticks < a.config.motion.deadlock_after_ticks
        ):
            return True
        if a.robot.current_task is not None and not a.ownership.owns(a.robot.current_task):
            a._idle()  # The protocol retains pending terminal evidence across this transition.
        blocked = self._occupied()
        known_goals = {task.position for task in a.tasks.values()}
        queue = deque([a.robot.position])
        paths: dict[Cell, tuple[Cell, ...]] = {a.robot.position: (a.robot.position,)}
        candidates: list[tuple[int, int, Cell]] = []
        while queue:
            position = queue.popleft()
            neighbors = grid.neighbors(position)
            if position != a.robot.position and position not in grid.chargers:
                pocket = len(neighbors) == 1 and any(len(grid.neighbors(n)) >= 3 for n in neighbors)
                if pocket or len(neighbors) >= 3 or parking:
                    candidates.append(
                        (
                            int(position in known_goals) * 2 + (0 if pocket else 1),
                            len(paths[position]),
                            position,
                        )
                    )
            for neighbor in neighbors:
                if neighbor not in blocked and neighbor not in paths:
                    paths[neighbor] = (*paths[position], neighbor)
                    queue.append(neighbor)
        if not candidates:
            return False
        _, _, goal = min(candidates)
        distance = len(paths[goal]) - 1
        if distance * a.config.energy.movement_per_cell >= a.robot.battery:
            return False
        self._resume = "task" if a.robot.current_task is not None else None
        self._emit(EventKind.ROBOT_YIELDED, "local retreat to pocket")
        return await self.plan(grid, goal, "park" if parking else "yield", temporary=True)
