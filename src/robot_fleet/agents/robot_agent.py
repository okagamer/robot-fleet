"""Independent asyncio robot actor with local Contract Net and execution state."""

import asyncio
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from fractions import Fraction
from types import MappingProxyType
from typing import Literal

from robot_fleet.agents.mobility import Mobility
from robot_fleet.agents.state_machine import transition_robot
from robot_fleet.communication.channel import Endpoint
from robot_fleet.communication.messages import (
    AnnouncementPayload,
    AwardPayload,
    BidPayload,
    Message,
)
from robot_fleet.models import (
    CommunicationStatus,
    Robot,
    RobotState,
    SimulationConfig,
    Task,
    TaskState,
)
from robot_fleet.models.events import EventKind
from robot_fleet.navigation import astar
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.clock import VirtualClock
from robot_fleet.simulation.journal import EventJournal
from robot_fleet.task_allocation.cost import (
    BidEstimate,
    choose_winner,
    effective_priority,
    estimate_bid,
)
from robot_fleet.task_allocation.ownership import OwnershipConfig, OwnershipNode
from robot_fleet.task_allocation.records import LeaseProposal

type Phase = Literal["inbox", "prepare", "execute"]


@dataclass(slots=True)
class _Command:
    phase: Phase
    grid: GridMap
    done: asyncio.Future[None]


@dataclass(slots=True)
class _Auction:
    task_id: str
    epoch: int
    deadline: float
    bids: dict[str, float] = field(default_factory=dict)


class RobotAgent:
    """One mailbox, ownership node, bid commitment and execution slot per robot.

    Actors do not read other actors or the engine's task registry. The journal is
    write-only for policy. Shared map updates represent world observations, not
    an allocation oracle. Each actor has a persistent asyncio command consumer;
    engine barriers provide deterministic order without wall-clock sleeps.
    """

    def __init__(
        self,
        robot: Robot,
        endpoint: Endpoint,
        members: tuple[str, ...],
        clock: VirtualClock,
        config: SimulationConfig,
        journal: EventJournal,
        tasks: tuple[Task, ...] = (),
        *,
        grid: GridMap | None = None,
    ) -> None:
        self.robot = robot
        self.endpoint = endpoint
        self.members = members
        self.clock = clock
        self.config = config
        self._grid = grid
        self.journal = journal
        self._tasks = {t.id: t for t in tasks}
        self._commands: asyncio.Queue[_Command] = asyncio.Queue()
        self._auctions: dict[tuple[str, int], _Auction] = {}
        self._announcements: list[Message] = []
        self._next_auction: dict[str, float] = {}
        self._bid_commitment: tuple[str, int, float] | None = None
        self._movement_credit = Fraction(0)
        self._service_elapsed = Fraction(0)
        self._route_revision = -1
        self._terminal_requested = False
        self._reported_terminal: set[str] = set()
        self._abandoned: set[str] = set()
        self.ownership = OwnershipNode(
            robot,
            endpoint,
            clock,
            members,
            run_id=journal.run_id,
            config=OwnershipConfig.from_auction(config.auction),
            on_message=self._observe,
            candidate_filter=self._admit,
        )
        for task in tasks:
            self.ownership.learn_task(task)
        self.mobility = Mobility(self) if config.motion.enabled else None

    @property
    def tasks(self) -> Mapping[str, Task]:
        return MappingProxyType(self._tasks)

    @property
    def available(self) -> bool:
        return (
            self.robot.state == RobotState.IDLE
            and (
                self.mobility is None or (not self.mobility.removed and self.mobility.mode is None)
            )
            and self.endpoint.connected
            and not self.ownership.pending_acceptance
            and not any(self.ownership.valid_owner(t) == self.robot.id for t in self._tasks)
        )

    def _admit(self, proposal: LeaseProposal) -> bool:
        task = self.ownership.tasks.get(proposal.task_id)
        return (
            self.available
            and proposal.task_id not in self._abandoned
            and self.ownership.valid_owner(proposal.task_id) is None
            and self._grid is not None
            and task is not None
            and self.bid_estimate(self._grid, task) is not None
        )

    def bid_estimate(self, grid: GridMap, task: Task) -> BidEstimate | None:
        if self.mobility is not None and not self.mobility.can_bid(task):
            return None
        return estimate_bid(
            grid,
            self.robot,
            task,
            self.config,
            minimum_battery=self.config.charging.minimum_bid_battery
            if self.mobility is not None
            else None,
        )

    def learn_task(self, task: Task) -> None:
        self.ownership.learn_task(task)
        self._tasks.setdefault(task.id, task)

    def _observe(self, message: Message) -> None:
        payload = message.payload
        if isinstance(payload, AnnouncementPayload) and payload.bid_deadline is not None:
            canonical = self.ownership.tasks.get(payload.task.id)
            task = payload.task
            if canonical is not None and (
                canonical.position,
                canonical.priority,
                canonical.created_at,
                canonical.service_duration,
            ) == (task.position, task.priority, task.created_at, task.service_duration):
                self._announcements.append(message)
        elif isinstance(payload, BidPayload):
            auction = self._auctions.get((payload.task_id, payload.epoch))
            if auction is not None and self.clock.time < auction.deadline:
                previous = auction.bids.get(message.sender_id)
                if previous is None or payload.cost < previous:
                    auction.bids[message.sender_id] = payload.cost
                    self.journal.emit(
                        EventKind.BID_RECEIVED,
                        self.robot.id,
                        payload.task_id,
                        (("bidder", message.sender_id), ("cost", payload.cost)),
                    )
        elif isinstance(payload, AwardPayload):
            if self._bid_commitment is not None and (
                self._bid_commitment[:2] == (payload.proposal.task_id, payload.proposal.epoch)
                and payload.proposal.owner_id != self.robot.id
            ):
                self._bid_commitment = None

    async def run(self) -> None:
        """Persistent independent actor loop; cancellation is the shutdown signal."""
        while True:
            command = await self._commands.get()
            self._grid = command.grid
            try:
                if command.phase == "inbox":
                    await self._inbox()
                elif command.phase == "prepare":
                    await self._prepare(command.grid)
                else:
                    await self._execute(command.grid)
            except Exception as error:
                if not command.done.done():
                    command.done.set_exception(error)
            else:
                if not command.done.done():
                    command.done.set_result(None)
            finally:
                self._commands.task_done()

    async def dispatch(self, phase: Phase, grid: GridMap) -> None:
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._commands.put_nowait(_Command(phase, grid, done))
        await done

    def _state(self, target: RobotState) -> None:
        old = self.robot.state
        self.robot = transition_robot(self.robot, target)
        self.ownership.robot = self.robot
        if old != target:
            self.journal.emit(
                EventKind.ROBOT_STATE_CHANGED,
                self.robot.id,
                self.robot.current_task,
                (("from", old.value), ("to", target.value)),
            )

    def _abandon(self) -> None:
        if self.robot.current_task is not None:
            self._abandoned.add(self.robot.current_task)
        self.ownership.suspend_execution()
        if self.mobility is not None:
            self.mobility.suspend()
        self._movement_credit = Fraction(0)
        self._service_elapsed = Fraction(0)
        self._bid_commitment = None
        self._terminal_requested = False
        self._auctions.clear()
        self._announcements.clear()

    def fail(self) -> None:
        if self.robot.state == RobotState.FAILED:
            return
        task_id = self.robot.current_task
        self._abandon()
        self._state(RobotState.FAILED)
        self.robot = replace(self.robot, communication_status=CommunicationStatus.DISCONNECTED)
        self.ownership.robot = self.robot
        self.journal.emit(EventKind.ROBOT_FAILED, self.robot.id, task_id)

    def disconnect(self) -> None:
        if self.robot.state in {RobotState.FAILED, RobotState.OFFLINE}:
            return
        self._abandon()
        self._state(RobotState.OFFLINE)
        self.robot = replace(
            self.robot,
            current_task=None,
            route=(),
            communication_status=CommunicationStatus.DISCONNECTED,
        )
        self.ownership.robot = self.robot

    def restore(self) -> None:
        if self.robot.state == RobotState.FAILED:
            self.robot = transition_robot(
                self.robot, RobotState.IDLE, recovery_battery=self.robot.battery
            )
        elif self.robot.state == RobotState.OFFLINE:
            self._state(RobotState.IDLE)
        else:
            return
        self.robot = replace(self.robot, communication_status=CommunicationStatus.CONNECTED)
        self.ownership.robot = self.robot
        self.journal.emit(EventKind.ROBOT_RESTORED, self.robot.id)

    async def _inbox(self) -> None:
        if not self.endpoint.connected:
            self.disconnect()
        if self.robot.state != RobotState.FAILED:
            await self.ownership.process_inbox()
        await self.ownership.tick()

    def _refresh_tasks(self) -> None:
        now = self.clock.time
        for task_id, source in self.ownership.tasks.items():
            task = self._tasks.setdefault(
                task_id,
                Task(
                    source.id,
                    source.position,
                    priority=source.priority,
                    created_at=source.created_at,
                    service_duration=source.service_duration,
                ),
            )
            record = self.ownership.ownership[task_id]
            if record.status == TaskState.WAITING:
                if task.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS}:
                    previous_owner = task.assigned_robot
                    task = task.requeue(now)
                    if previous_owner == self.robot.id:
                        self.journal.emit(EventKind.TASK_REQUEUED, self.robot.id, task_id)
                        if record.released_by is None:
                            self.journal.emit(EventKind.LEASE_EXPIRED, self.robot.id, task_id)
                self._abandoned.discard(task_id)
            elif record.owner_id is not None:
                if task.status in {TaskState.ASSIGNED, TaskState.IN_PROGRESS} and (
                    task.assigned_robot != record.owner_id
                ):
                    task = task.requeue(now)
                if task.status == TaskState.WAITING:
                    task = task.assign(record.owner_id, now)
                    if record.owner_id == self.robot.id:
                        self.journal.emit(
                            EventKind.TASK_ASSIGNED,
                            self.robot.id,
                            task_id,
                            (("epoch", record.epoch),),
                        )
                        self.journal.emit(EventKind.TASK_ACCEPTED, self.robot.id, task_id)
                if record.status in {TaskState.IN_PROGRESS, TaskState.COMPLETED} and (
                    task.status == TaskState.ASSIGNED
                ):
                    task = task.start(now)
                if record.status == TaskState.COMPLETED and task.status == TaskState.IN_PROGRESS:
                    task = task.complete(now)
                elif record.status == TaskState.FAILED and task.status != TaskState.FAILED:
                    task = task.fail(now)
                if record.status in {TaskState.COMPLETED, TaskState.FAILED} and (
                    task_id not in self._reported_terminal and record.owner_id == self.robot.id
                ):
                    self._reported_terminal.add(task_id)
                    self.journal.emit(
                        EventKind.TASK_COMPLETED
                        if record.status == TaskState.COMPLETED
                        else EventKind.TASK_FAILED,
                        self.robot.id,
                        task_id,
                    )
            self._tasks[task_id] = task

    def _idle(self) -> None:
        if self.mobility is not None:
            self.mobility.reset_task()
        self._state(RobotState.IDLE)
        self._movement_credit = Fraction(0)
        self._service_elapsed = Fraction(0)
        self._terminal_requested = False

    async def _release(self, reason: str) -> None:
        task_id = self.robot.current_task
        if task_id is not None and self.ownership.owns(task_id):
            await self.ownership.release(task_id)
            self.journal.emit(
                EventKind.TASK_RELEASED, self.robot.id, task_id, (("reason", reason),)
            )
        self._idle()
        self._refresh_tasks()

    async def _plan(self, grid: GridMap) -> None:
        if self.mobility is not None:
            await self.mobility.plan_task(grid)
            return
        task_id = self.robot.current_task
        assert task_id is not None
        task = self._tasks[task_id]
        path = (
            astar(grid, self.robot.position, task.position)
            if grid.is_walkable(task.position)
            else None
        )
        if path is None:
            if self._route_revision >= 0:
                self.journal.emit(
                    EventKind.REPLAN_FAILED, self.robot.id, task_id, (("reason", "map revision"),)
                )
            self.journal.emit(EventKind.ROUTE_UNREACHABLE, self.robot.id, task_id)
            await self._release("unreachable")
            return
        kind = EventKind.ROUTE_PLANNED if self._route_revision < 0 else EventKind.ROUTE_REPLANNED
        self.robot = replace(self.robot, route=path[1:])
        self.ownership.robot = self.robot
        self._route_revision = grid.revision
        self.journal.emit(
            kind,
            self.robot.id,
            task_id,
            (("distance", len(path) - 1), ("map_revision", grid.revision)),
        )
        if not self.robot.route:
            await self._start_service()
        else:
            self._state(RobotState.MOVING)

    async def _start_service(self) -> None:
        task_id = self.robot.current_task
        assert task_id is not None
        task = self._tasks[task_id]
        if task.status == TaskState.ASSIGNED:
            self._tasks[task_id] = task.start(self.clock.time)
        await self.ownership.start(task_id)
        self._state(RobotState.WORKING)
        self.journal.emit(EventKind.TASK_STARTED, self.robot.id, task_id)

    async def _prepare(self, grid: GridMap) -> None:
        self._refresh_tasks()
        if self.mobility is not None:
            await self.mobility.prepare(grid)
        if self.robot.state in {RobotState.FAILED, RobotState.OFFLINE}:
            return
        now = self.clock.time
        if self._bid_commitment is not None and now >= self._bid_commitment[2]:
            self._bid_commitment = None
        task_id = self.robot.current_task
        if task_id is not None:
            record = self.ownership.ownership[task_id]
            if record.status in {TaskState.COMPLETED, TaskState.FAILED}:
                self._idle()
            elif not self.ownership.owns(task_id):
                if not self._terminal_requested:
                    self._idle()
            else:
                assert record.certificate is not None
                remaining = record.certificate.proposal.expires_at - now
                if remaining <= self.config.auction.renewal_margin:
                    await self.ownership.renew(task_id)
                if (
                    self._service_elapsed >= Fraction(str(self._tasks[task_id].service_duration))
                    and not self.ownership.renewal_pending(task_id)
                    and remaining > self.config.auction.renewal_margin
                ):
                    self._terminal_requested = True
                    self._state(RobotState.WAITING)
                    await self.ownership.finish(task_id)
                elif (
                    grid.revision != self._route_revision and self.robot.state == RobotState.MOVING
                ):
                    await self._plan(grid)
        if self.robot.current_task is None:
            owned = sorted(t for t in self._tasks if self.ownership.owns(t))
            if owned:
                self._state(RobotState.WAITING)
                self.robot = replace(self.robot, current_task=owned[0])
                self.ownership.robot = self.robot
                self._route_revision = -1
                self._service_elapsed = Fraction(0)
                self._bid_commitment = None
                await self._plan(grid)
        await self._settle_auctions()
        await self._submit_bid(grid)
        await self._open_auctions()

    async def _settle_auctions(self) -> None:
        now = self.clock.time
        for key, auction in tuple(self._auctions.items()):
            if now < auction.deadline:
                continue
            self._auctions.pop(key)
            winner = choose_winner(auction.bids)
            self.journal.emit(
                EventKind.AUCTION_CLOSED,
                self.robot.id,
                auction.task_id,
                (("epoch", auction.epoch), ("winner", winner)),
            )
            self._next_auction[auction.task_id] = now + self.config.auction.retry_delay
            if winner is None or self.ownership.valid_owner(auction.task_id) is not None:
                continue
            record = self.ownership.ownership[auction.task_id]
            if record.status in {TaskState.COMPLETED, TaskState.FAILED}:
                continue
            try:
                await self.ownership.award(auction.task_id, winner, epoch=auction.epoch)
            except ValueError:
                continue  # A concurrently certified round already fenced this epoch.
            self._next_auction[auction.task_id] += self.config.auction.grant_timeout
            self.journal.emit(
                EventKind.TASK_AWARDED,
                self.robot.id,
                auction.task_id,
                (("epoch", auction.epoch), ("winner", winner)),
            )

    async def _submit_bid(self, grid: GridMap) -> None:
        now = self.clock.time
        announcements = self._announcements
        self._announcements = []

        def order(message: Message) -> tuple[int, float, str, str]:
            payload = message.payload
            assert isinstance(payload, AnnouncementPayload)
            task = payload.task
            return (
                -effective_priority(task, now, self.config.auction.aging_interval),
                task.created_at,
                task.id,
                message.sender_id,
            )

        for message in sorted(announcements, key=order):
            payload = message.payload
            assert isinstance(payload, AnnouncementPayload)
            deadline = payload.bid_deadline
            assert deadline is not None
            if now >= deadline or not self.available or self._bid_commitment is not None:
                continue
            if self.ownership.valid_owner(payload.task.id) is not None:
                continue
            record = self.ownership.ownership.get(payload.task.id)
            if (
                record is None
                or payload.epoch <= record.epoch
                or record.status in {TaskState.COMPLETED, TaskState.FAILED}
            ):
                continue
            estimate = self.bid_estimate(grid, payload.task)
            if estimate is None:
                continue
            self._bid_commitment = (
                payload.task.id,
                payload.epoch,
                deadline + self.config.auction.grant_timeout,
            )
            await self.ownership.bid(payload.task.id, estimate.cost, epoch=payload.epoch)
            self.journal.emit(
                EventKind.BID_SUBMITTED,
                self.robot.id,
                payload.task.id,
                (
                    ("epoch", payload.epoch),
                    ("cost", estimate.cost),
                    ("distance", estimate.distance),
                    ("energy", estimate.energy),
                ),
            )

    async def _open_auctions(self) -> None:
        now = self.clock.time
        slot_duration = (
            self.config.auction.bid_window
            + self.config.auction.grant_timeout
            + self.config.auction.retry_delay
        )
        slot = int(now / slot_duration)
        ordered = sorted(
            self._tasks.values(),
            key=lambda task: (
                -effective_priority(task, now, self.config.auction.aging_interval),
                task.created_at,
                task.id,
            ),
        )
        for task in ordered:
            if task.status != TaskState.WAITING or now < self._next_auction.get(task.id, 0):
                continue
            if self.ownership.valid_owner(task.id) is not None:
                continue
            if any(key[0] == task.id for key in self._auctions):
                continue
            seed = int.from_bytes(hashlib.sha256(task.id.encode()).digest()[:8], "big")
            if self.members[(seed + slot) % len(self.members)] != self.robot.id:
                continue
            epoch = self.ownership.next_epoch(task.id)
            deadline = now + self.config.auction.bid_window
            self._auctions[(task.id, epoch)] = _Auction(task.id, epoch, deadline)
            self.journal.emit(
                EventKind.AUCTION_STARTED,
                self.robot.id,
                task.id,
                (("epoch", epoch), ("bid_deadline", deadline)),
            )
            await self.ownership.announce(task, bid_deadline=deadline)

    def _consume(self, amount: float) -> bool:
        if self.mobility is not None and amount > 0:
            self.journal.emit(
                EventKind.ENERGY_CONSUMED,
                self.robot.id,
                details=(("amount", min(amount, self.robot.battery)),),
            )
        battery = max(0.0, self.robot.battery - amount)
        if battery == 0:
            self.fail()
        self.robot = replace(self.robot, battery=battery)
        self.ownership.robot = self.robot
        return battery > 0

    async def _execute(self, grid: GridMap) -> None:
        if self.mobility is not None:
            await self.mobility.execute(grid)
            return
        if self.robot.state in {RobotState.FAILED, RobotState.OFFLINE}:
            return
        dt = self.config.tick_duration
        if not self._consume(self.config.energy.idle_per_second * dt):
            return
        task_id = self.robot.current_task
        if task_id is None:
            return
        if not self.ownership.owns(task_id):
            if not self._terminal_requested:
                self._idle()
            return
        if self.robot.state == RobotState.MOVING:
            if grid.revision != self._route_revision:
                await self._plan(grid)
                if self.robot.state != RobotState.MOVING:
                    return
            self._movement_credit += Fraction(str(self.config.robot_speed)) * Fraction(str(dt))
            while self._movement_credit >= 1 and self.robot.route:
                destination = self.robot.route[0]
                if not self.ownership.owns(task_id) or not grid.is_walkable(destination):
                    return
                energy = self.config.energy.movement_per_cell
                if self.robot.battery - energy < self.config.energy.reserve_percent:
                    await self._release("energy reserve")
                    return
                source = self.robot.position
                self.robot = replace(
                    self.robot,
                    position=destination,
                    route=self.robot.route[1:],
                    velocity=(
                        (destination[0] - source[0]) * self.config.robot_speed,
                        (destination[1] - source[1]) * self.config.robot_speed,
                    ),
                    travelled_distance=self.robot.travelled_distance + 1,
                )
                self.ownership.robot = self.robot
                self._movement_credit -= 1
                self.journal.emit(
                    EventKind.ROBOT_MOVED,
                    self.robot.id,
                    task_id,
                    (("x", destination[0]), ("y", destination[1]), ("distance", 1)),
                )
                if not self._consume(energy):
                    return
            if not self.robot.route:
                self._movement_credit = Fraction(0)
                await self._start_service()
        elif self.robot.state == RobotState.WORKING:
            duration = Fraction(str(self._tasks[task_id].service_duration))
            work = min(Fraction(str(dt)), max(Fraction(0), duration - self._service_elapsed))
            if (
                self.robot.battery - float(work) * self.config.energy.working_per_second
                < self.config.energy.reserve_percent
            ):
                await self._release("energy reserve")
                return
            if not self._consume(float(work) * self.config.energy.working_per_second):
                return
            self._service_elapsed += work
