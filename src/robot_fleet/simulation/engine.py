"""Deterministic world scheduler; task allocation belongs exclusively to actors."""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from robot_fleet.agents.mobility import MobilitySnapshot
from robot_fleet.agents.robot_agent import Phase, RobotAgent
from robot_fleet.communication.faults import FaultConfig
from robot_fleet.communication.liveness import PeerView
from robot_fleet.communication.network import SimulatedNetwork
from robot_fleet.models import Robot, RobotState, Task, TaskState
from robot_fleet.models.events import DomainEvent, EventKind
from robot_fleet.models.motion import ChargingStation
from robot_fleet.models.validation import Cell, identifier, integer, number
from robot_fleet.navigation.charging import ChargerLedger, StationView
from robot_fleet.navigation.deadlock import DeadlockDetector
from robot_fleet.navigation.grid import GridMap
from robot_fleet.navigation.reservations import MovementIntent, Occupancy, ReservationTable
from robot_fleet.simulation.clock import VirtualClock
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.journal import EventJournal
from robot_fleet.simulation.metrics import MetricsSummary, summarize
from robot_fleet.simulation.scenarios import Scenario
from robot_fleet.task_allocation.records import OwnershipRecord


class RunStatus(StrEnum):
    COMPLETED = "COMPLETED"
    STEP_LIMIT = "STEP_LIMIT"
    TIME_LIMIT = "TIME_LIMIT"
    PAUSED = "PAUSED"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class AgentSnapshot:
    robot: Robot
    tasks: tuple[Task, ...]
    ownership: tuple[OwnershipRecord, ...]
    peers: tuple[PeerView, ...]
    mobility: MobilitySnapshot | None = None


@dataclass(frozen=True, slots=True)
class SimulationSnapshot:
    run_id: str
    ticks: int
    time: float
    running: bool
    grid: GridMap
    robots: tuple[Robot, ...]
    tasks: tuple[Task, ...]
    agents: tuple[AgentSnapshot, ...]
    collision_safe: bool = False
    occupancy: tuple[tuple[str, tuple[int, int]], ...] = ()
    stations: tuple[StationView, ...] = ()
    reservations: tuple[MovementIntent, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["grid"]["obstacles"] = sorted(self.grid.obstacles)
        result["grid"]["chargers"] = sorted(self.grid.chargers)
        return result


@dataclass(frozen=True, slots=True)
class RunResult:
    status: RunStatus
    steps: int
    metrics: MetricsSummary

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status.value, "steps": self.steps, "metrics": self.metrics.to_dict()}


class SimulationEngine:
    """Explicit virtual-time engine with actor barriers and bounded protocol rounds.

    Four communication/prepare rounds per tick settle zero-latency handshakes
    without an unbounded drain loop. Then virtual time advances once, due external
    inputs are applied, and each actor executes one physical interval. Latency,
    loss and membership use the simulated transport and ownership protocol.
    Snapshots/metrics aggregate replicas for observation only, not policy input.
    """

    def __init__(
        self, scenario: Scenario, *, run_id: str | None = None, record_traffic: bool = True
    ) -> None:
        if not isinstance(scenario, Scenario):
            raise ValueError("engine requires Scenario")
        if run_id is not None:
            identifier("run_id", run_id)
        self.scenario = scenario
        self._record_traffic = record_traffic
        self._base_run_id = scenario.name if run_id is None else run_id
        self._generation = 0
        self._stepping = False
        self._initialize()

    def _initialize(self) -> None:
        self.clock = VirtualClock(self.scenario.config.tick_duration, self.scenario.config.speed)
        self.grid = self.scenario.grid
        profile = "m4" if self.scenario.config.motion.enabled else "m3"
        self.run_id = f"{self._base_run_id}-{profile}-{self._generation}"
        self.journal = EventJournal(self.clock, self.run_id, on_event=self._observe_physics)
        self.network = SimulatedNetwork(
            self.clock,
            FaultConfig.from_communication(
                self.scenario.config.communication,
                self.scenario.config.seed,
            ),
            run_id=self.run_id,
            record_traffic=self._record_traffic,
        )
        members = tuple(robot.id for robot in self.scenario.robots)
        self._agents = {
            robot.id: RobotAgent(
                robot,
                self.network.register(robot.id, robot.position),
                members,
                self.clock,
                self.scenario.config,
                self.journal,
                self.scenario.tasks,
                grid=self.grid,
            )
            for robot in self.scenario.robots
        }
        self.occupancy = (
            Occupancy(self.grid, {r.id: r.position for r in self.scenario.robots})
            if self.scenario.config.motion.enabled
            else None
        )
        self.reservations = ReservationTable(self.scenario.config.motion)
        stations = self.scenario.stations or tuple(
            ChargingStation(
                f"grid-{x}-{y}",
                (x, y),
                charging_rate=self.scenario.config.energy.charging_per_second,
            )
            for x, y in sorted(self.grid.chargers)
        )
        self.chargers = ChargerLedger(stations)
        self.deadlocks = DeadlockDetector(self.scenario.config.motion.deadlock_after_ticks)
        self._motion_blocked = False
        self._failed_positions: dict[str, tuple[int, int]] = {}
        self._last_intents: dict[str, MovementIntent] = {}
        self._sense_physics()
        self._workers: list[asyncio.Task[None]] = []
        self._introduced = {task.id: task for task in self.scenario.tasks}
        self._actions = list(self.scenario.scheduled_events)
        for action in self._actions:
            self._validate_action(action)
        self._reserved_ids = set(self._introduced) | {
            action.task.id for action in self._actions if action.task is not None
        }
        self._initial_batteries = {robot.id: robot.battery for robot in self.scenario.robots}
        self._node_cursors = dict.fromkeys(members, 0)
        self._closed = False
        self._completion_logged = False
        self._pause_requested = False
        for task in self.scenario.tasks:
            self.journal.emit(EventKind.TASK_CREATED, task_id=task.id)
        self._collect_events()

    @property
    def agents(self) -> Mapping[str, RobotAgent]:
        return MappingProxyType(self._agents)

    @property
    def events(self) -> tuple[DomainEvent, ...]:
        return self.journal.events

    @property
    def timing_warnings(self) -> tuple[str, ...]:
        """Conservative loss-free liveness budgets, not additional safety assumptions."""
        config = self.scenario.config
        latency = config.communication.latency + config.communication.jitter
        tick = config.tick_duration
        warnings = []
        if latency > 0 and config.auction.grant_timeout <= 3 * (latency + tick):
            warnings.append("grant_timeout is below the conservative three-hop latency/tick budget")
        if config.auction.renewal_margin <= 2 * (latency + tick):
            warnings.append("renewal_margin may be too short for a request/grant exchange")
        if config.auction.lease_duration <= tick:
            warnings.append("lease_duration does not cover one physical tick")
        return tuple(warnings)

    def _boundary(self) -> None:
        if self._closed:
            raise ValueError("engine is closed; reset before reuse")
        if self._stepping:
            raise ValueError("engine controls require a tick boundary")

    def start(self) -> None:
        self._boundary()
        if not self.clock.running:
            self.clock.start()
            self.journal.emit(EventKind.SIMULATION_STARTED)

    def pause(self) -> None:
        """Freeze at a boundary; an in-flight tick acknowledges pause when it finishes."""
        if self._stepping and not self._closed:
            self._pause_requested = True
            return
        self._boundary()
        if self.clock.running:
            self.clock.pause()
            self.journal.emit(EventKind.SIMULATION_PAUSED)

    def _collect_events(self) -> None:
        for event in self.network.drain_events():
            self.journal.ingest(event)
        for robot_id, agent in self._agents.items():
            events = agent.ownership.events_since(self._node_cursors[robot_id])
            for event in events:
                self.journal.ingest(event)
            self._node_cursors[robot_id] += len(events)

    async def _phase(self, phase: Phase) -> None:
        await asyncio.gather(*(agent.dispatch(phase, self.grid) for agent in self._agents.values()))

    def _observe_physics(self, event: DomainEvent) -> None:
        """Keep transport sensing current at send time; never publish task authority."""
        if event.run_id != self.run_id or event.kind not in {
            EventKind.ROBOT_MOVED,
            EventKind.ROBOT_STATE_CHANGED,
        }:
            return
        assert event.robot_id is not None
        robot = self._agents[event.robot_id].robot
        if event.kind == EventKind.ROBOT_STATE_CHANGED and robot.state == RobotState.FAILED:
            self._failed_positions[robot.id] = robot.position
        self.network.update_position(robot.id, robot.position)
        self.network.set_robot_state(robot.id, robot.state)

    def _sense_physics(self) -> None:
        if self.occupancy is not None:
            positions = dict(self.occupancy.positions)
            views = self.chargers.views()
            unavailable_slots = frozenset(
                position
                for rid, position in positions.items()
                if position in self.grid.chargers
                and self._agents[rid].robot.state in {RobotState.FAILED, RobotState.OFFLINE}
            )
            for agent in self._agents.values():
                if agent.mobility is not None:
                    agent.mobility.observe(positions, views, unavailable_slots)

    def _sync_chargers(self) -> None:
        if self.occupancy is None:
            return
        for agent in self._agents.values():
            assert agent.mobility is not None
            request = agent.mobility.charge_request
            if request is None:
                if self.chargers.release(agent.robot.id):
                    self.journal.emit(EventKind.CHARGER_RELEASED, agent.robot.id)
            elif self.chargers.request(agent.robot.id, *request):
                self.journal.emit(
                    EventKind.CHARGER_REQUESTED,
                    agent.robot.id,
                    details=(("station_id", request[0]),),
                )
        for robot in self.chargers.allocate(self.occupancy.positions):
            self.journal.emit(EventKind.CHARGER_RESERVED, robot)
        self._sense_physics()

    async def _move_reserved(self) -> None:
        assert self.occupancy is not None
        rejected_this_tick: set[str] = set()
        self.reservations.reservations = ()
        self._last_intents = {}
        for substep in range(self.scenario.config.motion.max_substeps):
            intents = []
            for agent in self._agents.values():
                assert agent.mobility is not None
                if agent.robot.id not in rejected_this_tick:
                    intent = agent.mobility.intent(substep)
                    if intent is not None:
                        intents.append(intent)
                        self._last_intents[agent.robot.id] = intent
            if not intents:
                break
            result = self.reservations.resolve(
                self.occupancy,
                self.grid,
                tuple(intents),
                versions={
                    robot: agent.mobility.version
                    for robot, agent in self._agents.items()
                    if agent.mobility is not None
                },
                tick=self.clock.ticks,
                timestamp=self.clock.time,
                substep=substep,
                forbidden={slot: robot for robot, (_, slot) in self.chargers.reservations.items()},
            )
            self.occupancy.commit(result.accepted, self.grid)
            for intent in result.accepted:
                mobility = self._agents[intent.robot_id].mobility
                assert mobility is not None
                mobility.commit_pose(intent)
                self.journal.emit(
                    EventKind.MOVE_RESERVED,
                    intent.robot_id,
                    details=(("path_version", intent.path_version), ("substep", substep)),
                )
            self._publish_positions()
            self._sense_physics()
            for intent in result.accepted:
                mobility = self._agents[intent.robot_id].mobility
                assert mobility is not None
                await mobility.accepted(self.grid, intent)
            for rejected in result.rejected:
                robot = rejected.intent.robot_id
                rejected_this_tick.add(robot)
                mobility = self._agents[robot].mobility
                assert mobility is not None
                mobility.rejected(rejected)
                self.journal.emit(
                    EventKind.MOVE_REJECTED,
                    robot,
                    details=(
                        ("reason", rejected.reason.value),
                        ("blocking_robot", rejected.blocking_robot),
                    ),
                )
                if rejected.reason.value in {"VERTEX", "EDGE_SWAP", "OCCUPIED", "CHARGER_RESERVED"}:
                    self.journal.emit(
                        EventKind.MOVEMENT_CONFLICT,
                        robot,
                        details=(("reason", rejected.reason.value),),
                    )
                if rejected.reason.value == "EDGE_SWAP" and (
                    rejected.blocking_robot is None or robot < rejected.blocking_robot
                ):
                    self.journal.emit(EventKind.EDGE_SWAP_PREVENTED, robot)
            for robot in result.aging_winners:
                self.journal.emit(EventKind.STARVATION_PREVENTED, robot)
            self.assert_invariants()
        self._sync_chargers()
        edges = {
            robot: agent.mobility.blocker
            for robot, agent in self._agents.items()
            if agent.mobility is not None
            and agent.mobility.blocker is not None
            and agent.robot.state == RobotState.WAITING
        }
        passive = frozenset(
            robot
            for robot, agent in self._agents.items()
            if agent.robot.state == RobotState.IDLE
            or (
                agent.robot.state == RobotState.WAITING
                and not agent.robot.route
                and agent.robot.current_task is None
            )
        )
        update = self.deadlocks.update(self.clock.ticks, edges, passive)
        for group in update.detected:
            self.journal.emit(EventKind.DEADLOCK_DETECTED, details=(("members", ",".join(group)),))
        for group in update.resolved:
            self.journal.emit(EventKind.DEADLOCK_RESOLVED, details=(("members", ",".join(group)),))
        for group in update.recovery:
            candidates = sorted(
                group,
                key=lambda robot: self._recovery_key(robot),
                reverse=True,
            )
            for robot in candidates:
                mobility = self._agents[robot].mobility
                assert mobility is not None
                if await mobility.yield_robot(self.grid):
                    break
        active = [
            agent
            for agent in self._agents.values()
            if agent.mobility is not None
            and not agent.mobility.removed
            and agent.robot.state not in {RobotState.FAILED, RobotState.OFFLINE}
            and (
                agent.mobility.mode is not None
                or agent.robot.state
                in {RobotState.WAITING, RobotState.WORKING, RobotState.CHARGING}
            )
        ]
        blocked = [
            agent
            for agent in active
            if agent.mobility is not None
            and agent.mobility.wait_ticks >= self.scenario.config.motion.blocked_after_ticks
        ]
        # A diagnostic stop, not a proof of global MAPF impossibility. Future inputs
        # or active work/charging can resolve temporary blocking and must be honoured.
        if (
            blocked
            and len(blocked) == len(active)
            and not self._actions
            and all(agent.robot.state == RobotState.WAITING for agent in active)
        ):
            if not self._motion_blocked:
                self.journal.emit(
                    EventKind.MOTION_BLOCKED,
                    details=(("reason", "persistent physical blockage; recovery exhausted"),),
                )
            self._motion_blocked = True

    def _recovery_key(self, robot_id: str) -> tuple[int, int, int, int, str]:
        mobility = self._agents[robot_id].mobility
        assert mobility is not None
        return mobility.recovery_key()

    def _publish_positions(self) -> None:
        for robot_id, agent in self._agents.items():
            self.network.update_position(robot_id, agent.robot.position)
            self.network.set_robot_state(robot_id, agent.robot.state)

    def _validate_action(self, action: ScheduledAction) -> None:
        if not isinstance(action, ScheduledAction):
            raise ValueError("input must be ScheduledAction")
        for robot_id in (action.robot_id, action.peer_id):
            if robot_id is not None and robot_id not in self._agents:
                raise ValueError("input references unknown robot")
        if action.task is not None:
            self.grid.validate_cell(action.task.position, walkable=True)
            if not self._agents:
                raise ValueError("arrival requires at least one robot")
        if action.position is not None:
            self.grid.validate_cell(action.position)
            if action.position in self.grid.chargers:
                raise ValueError("cannot obstruct a charger")

    def schedule(self, action: ScheduledAction) -> None:
        """Schedule an external input; equal-time input order remains stable."""
        self._boundary()
        self._validate_action(action)
        if action.at < self.clock.time:
            raise ValueError("cannot schedule an input in the past")
        if action.task is not None:
            if action.task.id in self._reserved_ids:
                raise ValueError("duplicate runtime task ID")
            self._reserved_ids.add(action.task.id)
        self._actions.append(action)
        self._actions.sort(key=lambda entry: entry.at)

    def add_task(self, task: Task, *, robot_id: str | None = None) -> None:
        """Introduce work to one robot, not to every replica and never assign an owner."""
        self._boundary()
        action = ScheduledAction(self.clock.time, ActionKind.TASK_ARRIVAL, robot_id, task=task)
        self._validate_action(action)
        if task.id in self._reserved_ids:
            raise ValueError("duplicate runtime task ID")
        self._reserved_ids.add(task.id)
        self._apply_action(action)
        self._collect_events()

    def fail_robot(self, robot_id: str) -> None:
        self._boundary()
        action = ScheduledAction(self.clock.time, ActionKind.ROBOT_FAILURE, robot_id)
        self._validate_action(action)
        self._apply_action(action)
        self._collect_events()

    def request_maintenance(self, robot_id: str) -> None:
        self._boundary()
        self._apply_action(ScheduledAction(self.clock.time, ActionKind.MAINTENANCE, robot_id))
        self._collect_events()

    def disconnect_robot(self, robot_id: str) -> None:
        self._boundary()
        action = ScheduledAction(self.clock.time, ActionKind.DISCONNECT, robot_id)
        self._validate_action(action)
        self._apply_action(action)
        self._collect_events()

    def reconnect_robot(self, robot_id: str) -> None:
        self._boundary()
        action = ScheduledAction(self.clock.time, ActionKind.RECONNECT, robot_id)
        self._validate_action(action)
        self._apply_action(action)
        self._collect_events()

    def restore_robot(self, robot_id: str) -> None:
        self._boundary()
        action = ScheduledAction(self.clock.time, ActionKind.ROBOT_RESTORE, robot_id)
        self._validate_action(action)
        self._apply_action(action)
        self._collect_events()

    def edit_obstacle(self, position: Cell, *, add: bool) -> None:
        """Apply an existing map input immediately at a validated control boundary."""
        self._boundary()
        if not isinstance(add, bool):
            raise ValueError("add must be boolean")
        kind = ActionKind.OBSTACLE_ADD if add else ActionKind.OBSTACLE_REMOVE
        action = ScheduledAction(self.clock.time, kind, position=position)
        self._validate_action(action)
        self._apply_action(action)
        self._collect_events()

    def _apply_action(self, action: ScheduledAction) -> None:
        self._validate_action(action)
        agent = None if action.robot_id is None else self._agents[action.robot_id]
        kind = action.kind
        if kind == ActionKind.TASK_ARRIVAL:
            assert action.task is not None
            if action.task.id in self._introduced:
                raise ValueError("duplicate task arrival")
            seed = self._agents[min(self._agents)] if agent is None else agent
            seed.learn_task(action.task)
            self._introduced[action.task.id] = action.task
            self.journal.emit(EventKind.TASK_CREATED, seed.robot.id, action.task.id)
        elif kind == ActionKind.MAINTENANCE:
            assert agent is not None
            if (
                agent.mobility is None
                or not agent.mobility.charging_enabled
                or not self.chargers.stations
            ):
                raise ValueError("Обслуговування потребує режиму резервування та зарядної станції.")
            agent.mobility.request_maintenance()
        elif kind == ActionKind.ROBOT_FAILURE:
            assert agent is not None
            agent.fail()
            self.network.set_robot_state(agent.robot.id, RobotState.FAILED)
            self.network.disconnect_robot(agent.robot.id)
        elif kind == ActionKind.REMOVE_ROBOT:
            assert agent is not None
            if self.occupancy is None or agent.robot.state != RobotState.FAILED:
                raise ValueError("physical removal requires an M4 failed robot")
            assert agent.mobility is not None
            if not agent.mobility.removed:
                self.occupancy.remove(agent.robot.id)
                agent.mobility.removed = True
                self.chargers.release(agent.robot.id)
                self.journal.emit(EventKind.ROBOT_REMOVED, agent.robot.id)
        elif kind == ActionKind.DISCONNECT:
            assert agent is not None
            self.network.disconnect_robot(agent.robot.id)
            agent.disconnect()
            self.network.set_robot_state(agent.robot.id, agent.robot.state)
        elif kind in {ActionKind.ROBOT_RESTORE, ActionKind.RECONNECT}:
            assert agent is not None
            if kind == ActionKind.RECONNECT and agent.robot.state == RobotState.FAILED:
                raise ValueError("failed robot requires ROBOT_RESTORE, not RECONNECT")
            if agent.mobility is not None and agent.mobility.removed:
                raise ValueError("removed robots cannot be restored in place")
            agent.restore()
            self.network.set_robot_state(agent.robot.id, agent.robot.state)
            self.network.reconnect_robot(agent.robot.id)
        elif kind in {ActionKind.LINK_BLOCK, ActionKind.LINK_RESTORE}:
            assert action.robot_id is not None and action.peer_id is not None
            if kind == ActionKind.LINK_BLOCK:
                self.network.block_link(action.robot_id, action.peer_id)
            else:
                self.network.restore_link(action.robot_id, action.peer_id)
        else:
            assert action.position is not None
            if kind == ActionKind.OBSTACLE_ADD:
                if any(
                    a.robot.position == action.position
                    and (a.mobility is None or not a.mobility.removed)
                    for a in self._agents.values()
                ):
                    raise ValueError("cannot insert obstacle under a robot")
                self.grid = self.grid.add_obstacle(action.position)
                self.journal.emit(
                    EventKind.OBSTACLE_ADDED,
                    details=(("x", action.position[0]), ("y", action.position[1])),
                )
            else:
                self.grid = self.grid.remove_obstacle(action.position)
                self.journal.emit(
                    EventKind.OBSTACLE_REMOVED,
                    details=(("x", action.position[0]), ("y", action.position[1])),
                )
        self._motion_blocked = False
        self._sense_physics()

    def _apply_due_inputs(self) -> None:
        while self._actions and self._actions[0].at <= self.clock.time:
            action = self._actions.pop(0)
            if action.kind == ActionKind.MAINTENANCE:
                assert action.robot_id is not None
                if self._agents[action.robot_id].robot.state in {
                    RobotState.FAILED,
                    RobotState.OFFLINE,
                }:
                    self.journal.emit(EventKind.MAINTENANCE_UNAVAILABLE, action.robot_id)
                    continue
            self._apply_action(action)

    def assert_invariants(self) -> None:
        """Raise on split-brain execution, invalid motion, or terminal reopening."""
        executing: dict[str, str] = {}
        terminal = {
            task_id
            for agent in self._agents.values()
            for task_id, record in agent.ownership.ownership.items()
            if record.status in {TaskState.COMPLETED, TaskState.FAILED}
        }
        if self.occupancy is not None:
            if len(set(self.occupancy.positions.values())) != len(self.occupancy.positions):
                raise RuntimeError("physical vertex collision")
            if len({slot for _, slot in self.chargers.reservations.values()}) != len(
                self.chargers.reservations
            ):
                raise RuntimeError("charger capacity exceeded")
        for agent in self._agents.values():
            if agent.mobility is not None and agent.mobility.removed:
                continue
            if (
                self.occupancy is not None
                and not self._closed
                and agent.robot.state == RobotState.CHARGING
            ):
                claim = self.chargers.reservations.get(agent.robot.id)
                if claim is None or claim[1] != agent.robot.position:
                    raise RuntimeError("charging without a physical slot claim")
            self.grid.validate_cell(agent.robot.position, walkable=True)
            if (
                agent.robot.state == RobotState.FAILED
                and self._failed_positions.get(agent.robot.id, agent.robot.position)
                != agent.robot.position
            ):
                raise RuntimeError("failed robot moved")
            if (
                self.occupancy is not None
                and self.occupancy.robot_position(agent.robot.id) != agent.robot.position
            ):
                raise RuntimeError("physical pose projection disagrees with occupancy")
            owned = [task_id for task_id in agent.tasks if agent.ownership.owns(task_id)]
            if len(owned) > 1:
                raise RuntimeError("single-slot actor holds multiple executable tasks")
            for task_id in owned:
                if task_id in executing or task_id in terminal:
                    raise RuntimeError("split-brain or terminal task execution")
                executing[task_id] = agent.robot.id
            if agent.robot.state in {RobotState.MOVING, RobotState.WORKING} and (
                agent.robot.current_task not in owned
                and not (
                    agent.robot.state == RobotState.MOVING
                    and agent.mobility is not None
                    and agent.mobility.authorized()
                )
            ):
                raise RuntimeError("motion/service without live certified ownership")

    async def step(self) -> SimulationSnapshot:
        """Execute exactly one virtual tick, retaining the prior running/paused mode."""
        self._boundary()
        self._stepping = True
        was_running = self.clock.running
        self.clock.start()  # Explicit paused stepping also permits network delivery.
        try:
            if not self._workers:
                self._workers = [
                    asyncio.create_task(agent.run(), name=f"robot:{robot_id}")
                    for robot_id, agent in self._agents.items()
                ]
            self._apply_due_inputs()
            self._publish_positions()
            self._sense_physics()
            for _ in range(4):
                self.network.pump()
                await self._phase("inbox")
                await self._phase("prepare")
                self._collect_events()
            self._sync_chargers()
            self.clock.advance()
            self._apply_due_inputs()
            await self._phase("execute")
            if self.occupancy is not None:
                await self._move_reserved()
            self._publish_positions()
            self._collect_events()
            self.assert_invariants()
        finally:
            self._stepping = False
            if self._pause_requested:
                self._pause_requested = False
                self.pause()
            elif not was_running:
                self.clock.pause()
        return self.snapshot()

    def _observed_tasks(self) -> tuple[Task, ...]:
        result = []
        for task_id, introduced in sorted(self._introduced.items()):
            candidates = [
                (agent.ownership.ownership[task_id], agent.tasks[task_id], agent.robot.id)
                for agent in self._agents.values()
                if task_id in agent.tasks
            ]
            if not candidates:
                result.append(introduced)
                continue
            record, task, _ = max(
                candidates,
                key=lambda entry: (
                    entry[0].status in {TaskState.COMPLETED, TaskState.FAILED},
                    entry[0].epoch,
                    entry[0].owner_id == entry[2],
                    entry[1].version,
                    entry[2],
                ),
            )
            if record.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS} and (
                record.certificate is not None
                and self.clock.time >= record.certificate.proposal.expires_at
            ):
                if task.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS}:
                    task = task.requeue(self.clock.time)
            if record.status == TaskState.COMPLETED and task.status != TaskState.COMPLETED:
                if task.status == TaskState.ASSIGNED:
                    task = task.start(self.clock.time)
                if task.status == TaskState.IN_PROGRESS:
                    task = task.complete(self.clock.time)
            elif record.status == TaskState.FAILED and task.status != TaskState.FAILED:
                task = task.fail(self.clock.time)
            result.append(
                replace(
                    task,
                    attempt_count=max(
                        task.attempt_count,
                        self.journal.assignment_count(task_id),
                    ),
                )
            )
        return tuple(result)

    def snapshot(self) -> SimulationSnapshot:
        """Detached immutable observation; it is never fed back to the actors."""
        return SimulationSnapshot(
            self.run_id,
            self.clock.ticks,
            self.clock.time,
            self.clock.running,
            self.grid,
            tuple(agent.robot for agent in self._agents.values()),
            self._observed_tasks(),
            tuple(
                AgentSnapshot(
                    agent.robot,
                    tuple(agent.tasks[t] for t in sorted(agent.tasks)),
                    tuple(agent.ownership.ownership[t] for t in sorted(agent.ownership.ownership)),
                    agent.ownership.peers.views,
                    None if agent.mobility is None else agent.mobility.snapshot(),
                )
                for agent in self._agents.values()
            ),
            self.occupancy is not None,
            () if self.occupancy is None else tuple(sorted(self.occupancy.positions.items())),
            () if self.occupancy is None else self.chargers.views(),
            () if self.occupancy is None else self.reservations.reservations,
        )

    def metrics(self) -> MetricsSummary:
        summary = summarize(
            self.clock.time,
            tuple(a.robot for a in self._agents.values()),
            self._observed_tasks(),
            self._initial_batteries,
            self.journal.metric_events,
            pending_messages=self.network.pending,
        )
        counts = self.network.statistics
        return replace(
            summary,
            messages_sent=counts.get(EventKind.MESSAGE_SENT, 0),
            messages_delivered=counts.get(EventKind.MESSAGE_DELIVERED, 0),
            messages_dropped=counts.get(EventKind.MESSAGE_DROPPED, 0),
        )

    def _complete(self) -> bool:
        energy_busy = self.occupancy is not None and any(
            agent.mobility is not None
            and not agent.mobility.removed
            and agent.robot.state not in {RobotState.FAILED, RobotState.OFFLINE}
            and (
                agent.mobility.maintenance_remaining is not None
                or agent.mobility.mode in {"charge", "park", "yield"}
                or (
                    self.scenario.config.charging.enabled
                    and agent.robot.battery < self.scenario.config.charging.charge_seek_threshold
                )
            )
            for agent in self._agents.values()
        )
        return (
            not energy_busy
            and not any(
                action.kind in {ActionKind.TASK_ARRIVAL, ActionKind.MAINTENANCE}
                or (
                    action.kind in {ActionKind.ROBOT_RESTORE, ActionKind.RECONNECT}
                    and action.robot_id is not None
                    and (mobility := self._agents[action.robot_id].mobility) is not None
                    and mobility.maintenance_remaining is not None
                )
                for action in self._actions
            )
            and all(task.status == TaskState.COMPLETED for task in self._observed_tasks())
        )

    @property
    def outcome(self) -> RunStatus | None:
        """Read-only stop observation for interactive drivers; reuse core predicates."""
        if self._complete():
            return RunStatus.COMPLETED
        return RunStatus.BLOCKED if self._motion_blocked else None

    async def run_until_complete(
        self,
        *,
        max_steps: int = 10_000,
        max_sim_time: float = 300.0,
        observe: Callable[[SimulationSnapshot], None] | None = None,
    ) -> RunResult:
        integer("max_steps", max_steps, minimum=1)
        number("max_sim_time", max_sim_time, positive=True)
        if max_sim_time < self.clock.time:
            raise ValueError("max_sim_time cannot precede current virtual time")
        self.start()
        steps = 0
        status = RunStatus.STEP_LIMIT
        try:
            if observe is not None:
                observe(self.snapshot())
            while steps < max_steps and not self._complete():
                if self._motion_blocked:
                    status = RunStatus.BLOCKED
                    break
                if not self.clock.running:
                    status = RunStatus.PAUSED
                    break
                if self.clock.time + self.clock.tick_duration > max_sim_time + 1e-12:
                    status = RunStatus.TIME_LIMIT
                    break
                snapshot = await self.step()
                steps += 1
                if observe is not None:
                    observe(snapshot)
            if self._complete():
                status = RunStatus.COMPLETED
                if not self._completion_logged:
                    self.journal.emit(EventKind.SIMULATION_COMPLETED)
                    self._completion_logged = True
        finally:
            self.pause()
        return RunResult(status, steps, self.metrics())

    async def close(self) -> None:
        """Cancel actor consumers and close the transport; retained snapshots stay valid."""
        if self._stepping:
            raise ValueError("close requires a tick boundary")
        if self._closed:
            return
        self.clock.pause()
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        if self.occupancy is not None:
            for robot in tuple(self.chargers.requests):
                self.chargers.release(robot)
                self.journal.emit(EventKind.CHARGER_RELEASED, robot)
            self._sense_physics()
        await self.network.close()
        self._collect_events()
        self._closed = True

    async def reset(self) -> None:
        """Discard all agents, votes, messages, faults and RNG state; change run ID."""
        await self.close()
        self._generation += 1
        self._initialize()

    async def __aenter__(self) -> "SimulationEngine":
        self._boundary()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()
