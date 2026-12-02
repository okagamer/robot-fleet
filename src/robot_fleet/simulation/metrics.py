"""Serializable headless observations, deliberately excluded from allocation policy."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from typing import Any

from robot_fleet.models import Robot, RobotState, Task, TaskState
from robot_fleet.models.events import DomainEvent, EventKind
from robot_fleet.models.validation import integer


@dataclass(frozen=True, slots=True)
class RobotMetrics:
    robot_id: str
    distance: float
    energy_consumed: float
    completed_tasks: int
    movement_wait_time: float = 0.0
    charger_wait_time: float = 0.0
    charging_time: float = 0.0
    state_seconds: tuple[tuple[RobotState, float], ...] = ()
    task_moving_seconds: float = 0.0
    observed_seconds: float = 0.0
    utilization: float | None = None


@dataclass(frozen=True, slots=True)
class TaskMetrics:
    task_id: str
    status: TaskState
    assigned_robot: str | None
    created_at: float
    assigned_at: float | None
    started_at: float | None
    completed_at: float | None
    attempts: int
    waiting_seconds: float
    completion_seconds: float | None
    censored: bool


@dataclass(frozen=True, slots=True)
class RecoveryMetrics:
    task_id: str
    failed_robot: str
    new_robot: str
    failed_at: float
    reallocated_at: float
    delay: float


@dataclass(frozen=True, slots=True)
class MetricsSummary:
    elapsed: float
    tasks_total: int
    waiting: int
    assigned: int
    in_progress: int
    completed: int
    failed_tasks: int
    robots_total: int
    failed_robots: int
    offline_robots: int
    messages_sent: int
    messages_delivered: int
    messages_dropped: int
    messages_rejected: int
    messages_pending: int
    protocol_rejections: int
    auctions: int
    bids: int
    awards: int
    acceptances: int
    reassignments: int
    lease_renewals: int
    lease_expirations: int
    total_distance: float
    total_energy_consumed: float
    average_waiting_time: float | None
    average_completion_time: float | None
    makespan: float | None
    robots: tuple[RobotMetrics, ...]
    recoveries: tuple[RecoveryMetrics, ...]
    movement_conflicts: int = 0
    vertex_conflicts_prevented: int = 0
    edge_swaps_prevented: int = 0
    total_movement_wait_time: float = 0.0
    conflict_replans: int = 0
    deadlocks_detected: int = 0
    deadlocks_resolved: int = 0
    starvation_interventions: int = 0
    charging_sessions: int = 0
    charging_time: float = 0.0
    low_battery_releases: int = 0
    charger_wait_time: float = 0.0
    energy_failures: int = 0
    movement_intents_denied: int = 0

    tasks: tuple[TaskMetrics, ...] = ()
    replans: int = 0
    fleet_utilization: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def summarize(
    elapsed: float,
    robots: tuple[Robot, ...],
    tasks: tuple[Task, ...],
    initial_batteries: dict[str, float],
    events: tuple[DomainEvent, ...],
    *,
    pending_messages: int = 0,
) -> MetricsSummary:
    integer("pending_messages", pending_messages)
    counts = Counter(event.kind for event in events)
    states = Counter(task.status for task in tasks)
    created = {task.id: task.created_at for task in tasks}
    waiting_open = dict(created)
    waiting_totals = dict.fromkeys(created, 0.0)
    assignments: Counter[str] = Counter()
    transport_rejected = sum(
        event.kind == EventKind.MESSAGE_REJECTED
        and dict(event.details).get("component") == "network"
        for event in events
    )
    completion: dict[str, float] = {}
    completed_by: Counter[str] = Counter()
    renewals: set[tuple[str | None, object]] = set()
    pending_failures: dict[str, DomainEvent] = {}
    recoveries: list[RecoveryMetrics] = []
    for event in events:
        if event.kind == EventKind.TASK_ASSIGNED and event.task_id is not None:
            assignments[event.task_id] += 1
            since = waiting_open.pop(event.task_id, None)
            if since is not None:
                waiting_totals[event.task_id] += event.timestamp - since
            failure = pending_failures.pop(event.task_id, None)
            if failure is not None and failure.robot_id is not None and event.robot_id is not None:
                recoveries.append(
                    RecoveryMetrics(
                        event.task_id,
                        failure.robot_id,
                        event.robot_id,
                        failure.timestamp,
                        event.timestamp,
                        event.timestamp - failure.timestamp,
                    )
                )
        elif event.kind == EventKind.TASK_COMPLETED and event.task_id is not None:
            if event.task_id not in completion:
                completion[event.task_id] = event.timestamp
                if event.robot_id is not None:
                    completed_by[event.robot_id] += 1
        elif event.kind == EventKind.TASK_REQUEUED and event.task_id is not None:
            waiting_open.setdefault(event.task_id, event.timestamp)
        elif event.kind == EventKind.TASK_FAILED and event.task_id is not None:
            since = waiting_open.pop(event.task_id, None)
            if since is not None:
                waiting_totals[event.task_id] += event.timestamp - since
        elif event.kind == EventKind.LEASE_RENEWED:
            renewals.add((event.task_id, dict(event.details).get("epoch")))
        elif (
            event.kind in {EventKind.ROBOT_FAILED, EventKind.MAINTENANCE_REQUESTED}
            and event.task_id is not None
        ):
            pending_failures[event.task_id] = event

    for task in tasks:
        if task.completed_at is not None and task.id not in completion:
            completion[task.id] = task.completed_at
            if task.assigned_robot is not None:
                completed_by[task.assigned_robot] += 1
    per_robot = _robot_metrics(elapsed, robots, initial_batteries, events, completed_by)
    for task_id, since in waiting_open.items():
        waiting_totals[task_id] += elapsed - since
    waiting = list(waiting_totals.values())
    durations = [at - created[task_id] for task_id, at in completion.items()]
    task_rows = tuple(
        TaskMetrics(
            task.id,
            task.status,
            task.assigned_robot,
            task.created_at,
            task.assigned_at,
            task.started_at,
            completion.get(task.id),
            task.attempt_count,
            waiting_totals[task.id],
            completion[task.id] - task.created_at if task.id in completion else None,
            task.status not in {TaskState.COMPLETED, TaskState.FAILED},
        )
        for task in tasks
    )
    observed = sum(r.observed_seconds for r in per_robot)
    productive = sum(
        r.task_moving_seconds + dict(r.state_seconds)[RobotState.WORKING] for r in per_robot
    )
    return MetricsSummary(
        elapsed,
        len(tasks),
        states[TaskState.WAITING],
        states[TaskState.ASSIGNED],
        states[TaskState.IN_PROGRESS],
        states[TaskState.COMPLETED],
        states[TaskState.FAILED],
        len(robots),
        sum(r.state == RobotState.FAILED for r in robots),
        sum(r.state == RobotState.OFFLINE for r in robots),
        counts[EventKind.MESSAGE_SENT],
        counts[EventKind.MESSAGE_DELIVERED],
        counts[EventKind.MESSAGE_DROPPED],
        transport_rejected,
        pending_messages,
        counts[EventKind.MESSAGE_REJECTED] - transport_rejected,
        counts[EventKind.AUCTION_STARTED],
        counts[EventKind.BID_SUBMITTED],
        counts[EventKind.TASK_AWARDED],
        counts[EventKind.TASK_ACCEPTED],
        sum(max(0, attempts - 1) for attempts in assignments.values()),
        len(renewals),
        counts[EventKind.LEASE_EXPIRED],
        sum(r.distance for r in per_robot),
        sum(r.energy_consumed for r in per_robot),
        sum(waiting) / len(waiting) if waiting else None,
        sum(durations) / len(durations) if durations else None,
        max(completion.values()) if completion else None,
        per_robot,
        tuple(recoveries),
        counts[EventKind.MOVEMENT_CONFLICT],
        sum(
            event.kind == EventKind.MOVE_REJECTED and dict(event.details).get("reason") == "VERTEX"
            for event in events
        ),
        counts[EventKind.EDGE_SWAP_PREVENTED],
        sum(robot.movement_wait_time for robot in per_robot),
        sum(
            event.kind == EventKind.ROUTE_REPLANNED
            and dict(event.details).get("reason") == "robot conflict"
            for event in events
        ),
        counts[EventKind.DEADLOCK_DETECTED],
        counts[EventKind.DEADLOCK_RESOLVED],
        counts[EventKind.STARVATION_PREVENTED],
        counts[EventKind.CHARGING_STARTED],
        sum(robot.charging_time for robot in per_robot),
        sum(
            event.kind == EventKind.TASK_RELEASED
            and dict(event.details).get("reason") == "low battery"
            for event in events
        ),
        sum(robot.charger_wait_time for robot in per_robot),
        counts[EventKind.ENERGY_FAILURE],
        counts[EventKind.MOVE_REJECTED],
        task_rows,
        counts[EventKind.ROUTE_REPLANNED] + counts[EventKind.REPLAN_FAILED],
        productive / observed if observed else None,
    )


def _robot_metrics(
    elapsed: float,
    robots: tuple[Robot, ...],
    initial_batteries: dict[str, float],
    events: tuple[DomainEvent, ...],
    completed_by: Counter[str],
) -> tuple[RobotMetrics, ...]:
    # Scenario members start idle. Each transition closes the preceding interval.
    states = dict.fromkeys((r.id for r in robots), RobotState.IDLE)
    since = dict.fromkeys(states, 0.0)
    moving_for_task: set[str] = set()
    removed: set[str] = set()
    durations: defaultdict[tuple[str, RobotState], float] = defaultdict(float)
    task_motion: defaultdict[str, float] = defaultdict(float)
    energy: defaultdict[str, float] = defaultdict(float)
    wait: defaultdict[str, float] = defaultdict(float)
    queue: defaultdict[str, float] = defaultdict(float)
    charge: defaultdict[str, float] = defaultdict(float)

    def close_interval(robot_id: str, at: float) -> None:
        seconds = at - since[robot_id]
        durations[robot_id, states[robot_id]] += seconds
        if robot_id in moving_for_task:
            task_motion[robot_id] += seconds
        since[robot_id] = at

    for event in events:
        rid = event.robot_id
        if rid is None or rid not in states or rid in removed:
            continue
        if event.kind in {
            EventKind.ROBOT_STATE_CHANGED,
            EventKind.ROBOT_RESTORED,
            EventKind.ROBOT_REMOVED,
        }:
            close_interval(rid, event.timestamp)
            moving_for_task.discard(rid)
            if event.kind == EventKind.ROBOT_REMOVED:
                removed.add(rid)
            elif event.kind == EventKind.ROBOT_RESTORED:
                states[rid] = RobotState.IDLE
            else:
                states[rid] = RobotState(str(dict(event.details)["to"]))
                if states[rid] == RobotState.MOVING and event.task_id is not None:
                    moving_for_task.add(rid)
        elif event.kind in {
            EventKind.ENERGY_CONSUMED,
            EventKind.WAIT_INTERVAL,
            EventKind.CHARGING_INTERVAL,
        }:
            details = dict(event.details)
            value = details.get("amount" if event.kind == EventKind.ENERGY_CONSUMED else "duration")
            if not isinstance(value, (float, int)):
                continue
            if event.kind == EventKind.ENERGY_CONSUMED:
                energy[rid] += value
            elif event.kind == EventKind.CHARGING_INTERVAL:
                charge[rid] += value
            else:
                wait[rid] += value
                if details.get("reason") == "charger queue":
                    queue[rid] += value

    result = []
    for robot in robots:
        rid = robot.id
        if rid not in removed:
            close_interval(rid, elapsed)
        observed = since[rid]
        productive = task_motion[rid] + durations[rid, RobotState.WORKING]
        result.append(
            RobotMetrics(
                rid,
                robot.travelled_distance,
                energy.get(rid, max(0.0, initial_batteries[rid] - robot.battery)),
                completed_by[rid],
                wait[rid],
                queue[rid],
                charge[rid],
                tuple((state, durations[rid, state]) for state in RobotState),
                task_motion[rid],
                observed,
                productive / observed if observed else None,
            )
        )
    return tuple(result)
