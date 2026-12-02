"""Constrain Ollama to grounded Ukrainian statements selected for the current run."""

import json
from dataclasses import dataclass
from typing import Any

from robot_fleet.analytics.evidence import EVENT_LABELS, Evidence, event_id
from robot_fleet.simulation.engine import RunStatus

SYSTEM = (
    "Ти аналітик симуляції флоту. Обери доречні твердження, спираючись на дані. "
    "Поверни JSON з масивом items. Для кожного елемента скопіюй id і весь масив refs "
    "з доступного твердження. Упорядкуй за важливістю. Додай щонайменше один висновок "
    "і одну рекомендацію. Гіпотези додавай лише коли доречно. "
    "Використовуй тільки надані варіанти та не додавай власного тексту."
)


@dataclass(frozen=True, slots=True)
class Statement:
    id: str
    kind: str
    text: str
    refs: tuple[str, ...]


def candidates(evidence: Evidence) -> tuple[Statement, ...]:
    v = evidence.values()
    result = [
        Statement(
            "workload",
            "Висновки",
            "Стан завдань і завантаженість описують роботу флоту в цьому запуску.",
            ("tasks", "completed", "utilization"),
        ),
        Statement(
            "paired",
            "Рекомендації",
            "Повторити сценарій на парних зернах генератора та спільному горизонті "
            "спостереження. Порівняти частку завершення й завантаженість флоту.",
            ("completion_rate", "utilization", "elapsed"),
        ),
    ]

    def add(condition: bool, key: str, kind: str, text: str, *refs: str) -> None:
        if condition:
            result.append(Statement(key, kind, text, refs))

    add(
        evidence.status == RunStatus.COMPLETED,
        "completed_run",
        "Висновки",
        "Зафіксовано завершення симуляції. Середній час виконання описує завершені завдання.",
        "completed",
        "avg_completion",
    )
    add(
        bool(v["censored"]),
        "incomplete",
        "Виявлені проблеми та обмеження",
        "Частина завдань залишилася незавершеною на момент підбиття підсумку. "
        "Порівнювати лише середній час завершених завдань у цьому випадку недостатньо.",
        "censored",
        "avg_completion",
        "elapsed",
    )
    add(
        bool(v["charge_queue"]),
        "queue",
        "Можливі пояснення",
        "Доступність станцій могла обмежувати роботу флоту. "
        "Щоб перевірити цей вплив, потрібен окремий запуск зі зміненою місткістю.",
        "charge_queue",
        "charge_sessions",
        "utilization",
    )
    add(
        bool(v["charge_sessions"]),
        "capacity",
        "Рекомендації",
        "Перевірити, як зміна місткості та розташування станцій вплине на час у черзі "
        "і частку виконаних завдань за однакових початкових зарядів.",
        "charge_sessions",
        "charge_queue",
        "completion_rate",
    )
    add(
        bool(v["faults"] or v["maintenance"] or v["disconnections"] or v["links_down"]),
        "resilience",
        "Рекомендації",
        "Повторити сценарій із тією самою картою та завданнями без втручання, "
        "а потім окремо з відмовою та розривом зв’язку. Порівняти перепризначення "
        "і частку завершених завдань.",
        "faults",
        "maintenance",
        "disconnections",
        "links_down",
        "reassignments",
        "completion_rate",
    )
    add(
        bool(v["recoveries"]),
        "recovered",
        "Висновки",
        "Рушій зафіксував перепризначення після відмови або запиту на обслуговування. "
        "Середня затримка охоплює спостережені відновлені випадки.",
        "recoveries",
        "recovery_delay",
        "reassignments",
    )
    add(
        bool(v["denied"] or v["deadlocks"]),
        "congestion",
        "Можливі пояснення",
        "Спільні маршрути могли підсилити очікування руху. "
        "Це можна перевірити на тій самій роботі флоту зі зміненою геометрією проходів.",
        "denied",
        "motion_wait",
        "deadlocks",
    )
    add(
        bool(v["denied"] or v["deadlocks"] or v["motion_stops"]),
        "map",
        "Рекомендації",
        "Порівняти геометрію проходів або розмір флоту за сталих умов заряджання. "
        "Виміряти відхилені переміщення, блокування та час очікування.",
        "denied",
        "deadlocks",
        "motion_wait",
    )
    for event in evidence.events:
        name = EVENT_LABELS[event.kind]
        if event.kind.value in {"TASK_REALLOCATED", "MOTION_BLOCKED", "ROBOT_FAILED"}:
            key = event_id(event)
            add(
                True,
                f"sample_{key}",
                "Висновки",
                f"У журналі цього запуску є показова подія «{name}».",
                key,
            )
            break
    return tuple(result)


def schema(options: tuple[Statement, ...]) -> dict[str, Any]:
    refs = sorted({ref for item in options for ref in item.refs})
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["items"],
        "properties": {
            "items": {
                "type": "array",
                "minItems": 2,
                "maxItems": 7,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "refs"],
                    "properties": {
                        "id": {"type": "string", "enum": [item.id for item in options]},
                        "refs": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": max(len(item.refs) for item in options),
                            "items": {"type": "string", "enum": refs},
                        },
                    },
                },
            }
        },
    }


def prompt(evidence: Evidence, options: tuple[Statement, ...]) -> str:
    return json.dumps(
        {
            "стан": evidence.status,
            "резервування": evidence.collision_safe,
            "показники": {f.id: [f.label, f.value, f.unit] for f in evidence.facts},
            "приклади_подій": {
                event_id(e): [EVENT_LABELS[e.kind], e.timestamp] for e in evidence.events
            },
            "твердження": [
                {"id": c.id, "вид": c.kind, "текст": c.text, "refs": c.refs} for c in options
            ],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def validate(content: str, options: tuple[Statement, ...]) -> tuple[Statement, ...]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("повтор ключа JSON")
        return result

    data = json.loads(content, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or set(data) != {"items"}:
        raise ValueError("неправильна структура JSON")
    raw = data["items"]
    if not isinstance(raw, list) or not 2 <= len(raw) <= 7:
        raise ValueError("неправильна кількість тверджень")
    ids = {item.id: item for item in options}
    selected: list[Statement] = []
    for item in raw:
        if (
            not isinstance(item, dict)
            or set(item) != {"id", "refs"}
            or not isinstance(item["id"], str)
            or item["id"] not in ids
        ):
            raise ValueError("невідоме твердження")
        statement = ids.pop(item["id"])
        if item["refs"] != list(statement.refs):
            raise ValueError("некоректне посилання на факти")
        selected.append(statement)
    if not {"Висновки", "Рекомендації"} <= {item.kind for item in selected}:
        raise ValueError("бракує висновку або рекомендації")
    return tuple(selected)
