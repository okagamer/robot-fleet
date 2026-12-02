"""Programmatic facts from the authoritative summary and event journal."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from robot_fleet.models import CommunicationStatus, RobotState
from robot_fleet.models.events import DomainEvent, EventKind
from robot_fleet.simulation.engine import RunStatus, SimulationSnapshot
from robot_fleet.simulation.metrics import MetricsSummary, RecoveryMetrics, RobotMetrics


class Section(StrEnum):
    OVERVIEW = "Загальна характеристика"
    TASKS = "Виконання завдань"
    USAGE = "Завантаженість роботів"
    ENERGY = "Енергоспоживання й заряджання"
    FAULTS = "Відмови та зв’язок"
    MOTION = "Конфлікти руху, блокування та простої"
    REALLOCATION = "Перепризначення завдань"


STATUS = {
    RunStatus.COMPLETED: "Симуляцію завершено",
    RunStatus.BLOCKED: "Рух заблоковано",
    RunStatus.TIME_LIMIT: "Досягнуто межі часу",
    RunStatus.STEP_LIMIT: "Досягнуто межі кроків",
    RunStatus.PAUSED: "Симуляцію призупинено",
}

EVENT_LABELS = {
    EventKind.ROBOT_FAILED: "Відмова робота",
    EventKind.ROBOT_RESTORED: "Робота відновлено",
    EventKind.ROBOT_DISCONNECTED: "Робота від’єднано",
    EventKind.ROBOT_CONNECTED: "Робота під’єднано",
    EventKind.LINK_DOWN: "Канал зв’язку розірвано",
    EventKind.LINK_RESTORED: "Канал зв’язку відновлено",
    EventKind.MAINTENANCE_REQUESTED: "Запит на обслуговування",
    EventKind.MAINTENANCE_COMPLETED: "Обслуговування завершено",
    EventKind.CHARGING_STARTED: "Заряджання розпочато",
    EventKind.CHARGING_COMPLETED: "Заряджання завершено",
    EventKind.ENERGY_FAILURE: "Відмова через нестачу заряду",
    EventKind.DEADLOCK_DETECTED: "Виявлено взаємне блокування",
    EventKind.DEADLOCK_RESOLVED: "Взаємне блокування усунено",
    EventKind.MOTION_BLOCKED: "Рух заблоковано",
    EventKind.TASK_REALLOCATED: "Завдання перепризначено",
    EventKind.LEASE_EXPIRED: "Строк права на виконання минув",
}


@dataclass(frozen=True, slots=True)
class Fact:
    id: str
    section: Section
    label: str
    value: int | float | None
    unit: str = ""


@dataclass(frozen=True, slots=True)
class Evidence:
    scenario: str
    run_id: str
    status: RunStatus
    collision_safe: bool
    facts: tuple[Fact, ...]
    events: tuple[DomainEvent, ...]
    robots: tuple[RobotMetrics, ...]
    recoveries: tuple[RecoveryMetrics, ...]

    def values(self) -> dict[str, int | float | None]:
        return {fact.id: fact.value for fact in self.facts}


def percent(value: float | None) -> float | None:
    return None if value is None else 100 * value


def event_id(event: DomainEvent) -> str:
    return f"e{event.sequence}"


def prepare(
    scenario: str,
    snapshot: SimulationSnapshot,
    status: RunStatus,
    metrics: MetricsSummary,
    events: Iterable[DomainEvent],
) -> Evidence:
    counts: Counter[EventKind] = Counter()
    samples: list[DomainEvent] = []
    for event in events:
        if event.kind in EVENT_LABELS:
            counts[event.kind] += 1
            if counts[event.kind] <= 2:
                samples.append(event)

    m = metrics
    facts: list[Fact] = []

    def group(section: Section, *rows: tuple[str, str, int | float | None, str]) -> None:
        facts.extend(Fact(key, section, label, value, unit) for key, label, value, unit in rows)

    group(
        Section.OVERVIEW,
        ("elapsed", "Тривалість спостереження", m.elapsed, "с"),
        ("robots", "Роботів у підсумковому стані", m.robots_total, ""),
        ("steps", "Тактів симуляції", snapshot.ticks, ""),
    )
    group(
        Section.TASKS,
        ("tasks", "Завдань надійшло", m.tasks_total, ""),
        ("completed", "Завдань виконано", m.completed, ""),
        (
            "completion_rate",
            "Частка виконаних завдань",
            percent(m.completed / m.tasks_total if m.tasks_total else None),
            "%",
        ),
        ("waiting", "Завдань очікує призначення", m.waiting, ""),
        ("assigned", "Завдань призначено, виконання не розпочато", m.assigned, ""),
        ("in_progress", "Завдань виконується", m.in_progress, ""),
        ("failed_tasks", "Завдань завершено невдачею", m.failed_tasks, ""),
        ("censored", "Незавершених спостережень", sum(t.censored for t in m.tasks), ""),
        ("avg_wait", "Середній спостережений час очікування", m.average_waiting_time, "с"),
        ("avg_completion", "Середній час тільки виконаних завдань", m.average_completion_time, "с"),
        ("makespan", "Модельний час останнього завершення", m.makespan, "с"),
    )
    group(
        Section.USAGE,
        ("utilization", "Завантаженість флоту", percent(m.fleet_utilization), "%"),
        (
            "idle",
            "Час усіх роботів у стані «Вільний»",
            sum(dict(r.state_seconds).get(RobotState.IDLE, 0) for r in m.robots),
            "с",
        ),
        ("distance", "Пробіг флоту", m.total_distance, "клітин"),
    )
    group(
        Section.ENERGY,
        ("energy", "Сума витрат заряду всіх роботів", m.total_energy_consumed, "%"),
        ("charge_sessions", "Розпочатих сеансів заряджання", m.charging_sessions, ""),
        ("charge_time", "Час заряджання всіх роботів", m.charging_time, "с"),
        ("charge_queue", "Час усіх роботів у чергах на заряджання", m.charger_wait_time, "с"),
        ("energy_failures", "Відмов через нестачу заряду", m.energy_failures, ""),
        ("battery_releases", "Завдань звільнено через низький заряд", m.low_battery_releases, ""),
    )
    group(
        Section.FAULTS,
        ("faults", "Подій відмови роботів", counts[EventKind.ROBOT_FAILED], ""),
        ("failed_robots", "Роботів у стані відмови наприкінці", m.failed_robots, ""),
        (
            "offline",
            "Роботів поза мережею наприкінці",
            sum(r.communication_status != CommunicationStatus.CONNECTED for r in snapshot.robots),
            "",
        ),
        ("restored", "Подій відновлення роботів", counts[EventKind.ROBOT_RESTORED], ""),
        ("disconnections", "Подій від’єднання роботів", counts[EventKind.ROBOT_DISCONNECTED], ""),
        ("links_down", "Подій розриву каналів", counts[EventKind.LINK_DOWN], ""),
        ("messages_sent", "Повідомлень надіслано", m.messages_sent, ""),
        ("messages_delivered", "Повідомлень доставлено", m.messages_delivered, ""),
        ("dropped", "Повідомлень втрачено", m.messages_dropped, ""),
        ("messages_pending", "Повідомлень очікує доставки", m.messages_pending, ""),
        ("maintenance", "Запитів на обслуговування", counts[EventKind.MAINTENANCE_REQUESTED], ""),
    )
    group(
        Section.MOTION,
        ("conflicts", "Подій конфлікту руху", m.movement_conflicts, ""),
        ("denied", "Відхилених намірів руху", m.movement_intents_denied, ""),
        ("swaps", "Відвернених зустрічних переміщень", m.edge_swaps_prevented, ""),
        (
            "motion_wait",
            "Час очікування руху всіх роботів",
            m.total_movement_wait_time,
            "с",
        ),
        ("deadlocks", "Взаємних блокувань виявлено", m.deadlocks_detected, ""),
        ("resolved", "Взаємних блокувань усунено", m.deadlocks_resolved, ""),
        ("conflict_replans", "Перепланувань через конфлікт", m.conflict_replans, ""),
        ("motion_stops", "Подій зупинки через блокування", counts[EventKind.MOTION_BLOCKED], ""),
    )
    group(
        Section.REALLOCATION,
        ("reassignments", "Повторних призначень", m.reassignments, ""),
        ("expired", "Подій закінчення права на виконання", m.lease_expirations, ""),
        (
            "recoveries",
            "Зафіксованих відновлень завдань після відмови або обслуговування",
            len(m.recoveries),
            "",
        ),
        (
            "recovery_delay",
            "Середній час до перепризначення у відновлених випадках",
            sum(r.delay for r in m.recoveries) / len(m.recoveries) if m.recoveries else None,
            "с",
        ),
    )
    return Evidence(
        scenario,
        snapshot.run_id,
        status,
        snapshot.collision_safe,
        tuple(facts),
        tuple(samples),
        m.robots,
        m.recoveries,
    )
