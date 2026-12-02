"""Export the same validated report as Ukrainian Markdown or standalone HTML."""

import re
from dataclasses import dataclass
from html import escape

from robot_fleet.analytics.evidence import (
    EVENT_LABELS,
    STATUS,
    Evidence,
    Fact,
    Section,
    event_id,
    percent,
)
from robot_fleet.analytics.interpretation import Statement, candidates
from robot_fleet.analytics.ollama import Model
from robot_fleet.simulation.engine import RunStatus

_SUMMARY_FACTS = frozenset({"elapsed", "tasks", "completed", "completion_rate", "utilization"})
_TECHNICAL_FACTS = frozenset({"steps", "messages_sent", "messages_delivered", "messages_pending"})
_NO_EVENTS = {
    Section.ENERGY: "Витрат заряду та заряджання не зафіксовано.",
    Section.FAULTS: "Відмов і втрат зв’язку за цей запуск не зафіксовано.",
    Section.MOTION: "Конфліктів руху, блокувань і очікування руху не зафіксовано.",
    Section.REALLOCATION: "Перепризначень завдань не зафіксовано.",
}


@dataclass(frozen=True, slots=True)
class Generation:
    runtime: str
    model: Model
    seconds: float
    parameters: tuple[tuple[str, int | float | bool], ...]


@dataclass(frozen=True, slots=True)
class Report:
    evidence: Evidence
    statements: tuple[Statement, ...] = ()
    generation: Generation | None = None
    notice: str = ""

    def highlights(self) -> tuple[Fact, ...]:
        """Pick the facts readers need in a single-run report."""
        return tuple(
            fact
            for fact in self.evidence.facts
            if fact.value is not None
            and (fact.value != 0 or fact.id in _SUMMARY_FACTS)
            and fact.id not in _TECHNICAL_FACTS
            and (fact.id != "makespan" or self.evidence.status != RunStatus.COMPLETED)
        )

    def sections(
        self,
        *,
        include_facts: bool = True,
        include_notice: bool = True,
    ) -> list[tuple[str, list[str]]]:
        e = self.evidence
        overview = [
            f"Сценарій «{e.scenario}», запуск {e.run_id}. {STATUS[e.status]}.",
            "Резервування клітин увімкнено."
            if e.collision_safe
            else "Резервування клітин вимкнено. Показники захисту руху обмежені цим режимом.",
        ]
        if self.generation:
            g = self.generation
            overview.extend(
                (
                    f"Локальна модель {g.model.name} ({g.model.quantization}), "
                    f"ідентифікатор збірки {g.model.digest}, Ollama {g.runtime}.",
                    f"Час запиту й перевірки {number(g.seconds, 'с')}. Параметри генерації "
                    + ", ".join(f"{key}={str(val).lower()}" for key, val in g.parameters)
                    + ".",
                )
            )
        else:
            overview.append("Режим статистичного звіту.")
        if self.notice and include_notice:
            overview.append(self.notice)

        sections = [(str(s), [*overview] if s == Section.OVERVIEW else []) for s in Section]
        grouped = dict(sections)
        highlights = self.highlights()
        facts = {f.id: f"{f.label} — {number(f.value, f.unit)}" for f in highlights}
        visible_sections = {fact.section for fact in highlights}
        for section, message in _NO_EVENTS.items():
            if section not in visible_sections:
                if section == Section.MOTION and not e.collision_safe:
                    message = "Резервування руху було вимкнено для цього запуску."
                grouped[section].append(message)
        if include_facts:
            for f in highlights:
                grouped[f.section].append(f"{facts[f.id]} [{f.id}]")
        for r in e.robots:
            stats = [
                f"виконано завдань {r.completed_tasks}"
                if r.completed_tasks
                else "без виконаних завдань"
            ]
            if r.utilization:
                stats.append(f"завантаженість {number(percent(r.utilization), '%')}")
            if r.distance:
                stats.append(f"пробіг {number(r.distance, 'клітин')}")
            if r.energy_consumed:
                stats.append(f"витрачено {number(r.energy_consumed, '%')} заряду")
            if r.charging_time:
                stats.append(f"заряджання {number(r.charging_time, 'с')}")
            grouped[Section.USAGE].append(f"{r.robot_id} · " + ", ".join(stats))
        for recovery in e.recoveries:
            grouped[Section.REALLOCATION].append(
                f"{recovery.task_id} · {recovery.failed_robot} → {recovery.new_robot}, "
                f"{number(recovery.failed_at, 'с')} → {number(recovery.reallocated_at, 'с')}, "
                f"затримка {number(recovery.delay, 'с')}"
            )
        sample = []
        for event in e.events:
            key = event_id(event)
            subjects = ", ".join(s for s in (event.robot_id, event.task_id) if s)
            facts[key] = f"{EVENT_LABELS[event.kind]} — {number(event.timestamp, 'с')}"
            sample.append(f"{facts[key]}{f' ({subjects})' if subjects else ''} [{key}]")
        if sample:
            sections.append(("Вибрані події журналу", sample))

        limitations = [
            "Підсумки стосуються одного запуску. Для оцінки впливу окремого чинника "
            "потрібні порівняльні експерименти зі спільними умовами.",
            "Завантаженість охоплює рух із завданням і його виконання.",
        ]
        if "energy" in facts:
            limitations.append(
                "Витрати заряду рахуються від повного заряду кожної батареї. "
                "Сума витрат усіх роботів може перевищувати 100 %."
            )
        if {"idle", "charge_time", "charge_queue", "motion_wait"} & facts.keys():
            limitations.append(
                "Час у підсумкових рядках додається за роботами. Якщо двоє роботів "
                "чекали одночасно по 10 с, сумарне очікування становить 20 с."
            )
        findings: dict[str, list[str]] = {
            "Виявлені проблеми та обмеження": limitations,
            "Висновки": [],
            "Можливі пояснення": [],
            "Рекомендації": [],
        }
        selected = self.statements or tuple(
            statement for statement in candidates(e) if statement.kind != "Можливі пояснення"
        )
        for statement in selected:
            basis = " · ".join(f"{facts[ref]} [{ref}]" for ref in statement.refs if ref in facts)
            annotation = f" Підстави — {basis}." if basis else ""
            findings[statement.kind].append(statement.text + annotation)
        sections.extend((name, rows) for name, rows in findings.items() if rows)
        return sections

    def markdown(self) -> str:
        def literal(value: str) -> str:
            cleaned = " ".join(value.split())
            return re.sub(r"([\\`*_\[\]{}|])", r"\\\1", escape(cleaned, quote=False))

        parts = ["# Аналітичний звіт симуляції"]
        for title, rows in self.sections():
            parts.append(f"## {title}\n\n" + "\n".join(f"- {literal(row)}" for row in rows))
        return "\n\n".join(parts) + "\n"

    def html(self) -> str:
        content = []
        for title, rows in self.sections():
            bullets = "".join(f"<li>{escape(row)}</li>" for row in rows)
            content.append(f"<h2>{escape(title)}</h2><ul>{bullets}</ul>")
        return (
            '<!doctype html><html lang="uk"><head><meta charset="utf-8">'
            "<title>Аналітичний звіт симуляції</title>"
            "<style>body{max-width:900px;margin:32px auto;padding:0 20px;"
            "color:#203449;background:#fff;font:16px/1.55 sans-serif}"
            "h1{color:#132b41}h2{color:#2454a6;font-size:1.2em}"
            "li{margin-bottom:4px}</style></head><body>"
            "<h1>Аналітичний звіт симуляції</h1>" + "".join(content) + "</body></html>\n"
        )


def number(value: int | float | None, unit: str = "") -> str:
    if value is None:
        return "немає даних"
    formatted = f"{value:.3f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
    return formatted.replace(".", ",") + (f" {unit}" if unit else "")
