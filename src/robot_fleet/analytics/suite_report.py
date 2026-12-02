"""Offline HTML report for the scenario suite, with grouped bar charts."""

from __future__ import annotations

from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

from robot_fleet.analytics.evidence import STATUS
from robot_fleet.analytics.report import number
from robot_fleet.simulation.engine import RunStatus

if TYPE_CHECKING:
    from robot_fleet.simulation.scenario_suite import SuiteRun

_STATUS = {key.value: text for key, text in STATUS.items()} | {"ERROR": "Помилка симуляції"}
_COLORS = {
    "COMPLETED": ("#4654a4", "Завершено"),
    "TIME_LIMIT": ("#9a5808", "Ліміт часу"),
    "BLOCKED": ("#a92f48", "Заблоковано"),
    "ERROR": ("#6331a6", "Помилка"),
    "STEP_LIMIT": ("#365a97", "Ліміт кроків"),
    "PAUSED": ("#61738a", "На паузі"),
}


def _meter_chart(rows: list[tuple[str, float | None, str]], maximum: float) -> str:
    bars = []
    for title, value, caption in rows:
        meter = (
            '<div class="empty-bar"></div>'
            if value is None
            else (
                f'<meter value="{value}" min="0" max="{maximum}" aria-label="{escape(caption)}">'
                f"{escape(caption)}</meter>"
            )
        )
        bars.append(
            f'<div class="bar"><span>{escape(title)}</span>{meter}'
            f"<strong>{escape(caption)}</strong></div>"
        )
    return "".join(bars)


def _charts(groups: dict[str, list[SuiteRun]]) -> str:
    outcome_rows = []
    completion_rows: list[tuple[str, float | None, str]] = []
    time_rows: list[tuple[str, float | None, str]] = []
    used = {r.status for runs in groups.values() for r in runs}

    for group, runs in groups.items():
        counts = Counter(run.status for run in runs)
        stacked = []
        caption = []
        for status, (color, name) in _COLORS.items():
            if count := counts[status]:
                caption.append(f"{name} {count}")
                stacked.append(
                    f'<span style="width:{100 * count / len(runs)}%;background:{color}">'
                    f"{count}</span>"
                )
        outcome_rows.append(
            f'<div class="bar"><span>{escape(group)}</span>'
            f'<div class="stack" aria-label="{escape(", ".join(caption))}">'
            f"{''.join(stacked)}</div><strong>{len(runs)}</strong></div>"
        )
        measured = [r for r in runs if r.result is not None]
        completed = sum(r.result.metrics.completed for r in runs if r.result is not None)
        planned = sum(r.case.planned_tasks for r in measured)
        completion_rows.append(
            (
                group,
                completed / planned if planned else None,
                f"{completed} / {planned}" if planned else "немає даних",
            )
        )
        times = [
            r.result.metrics.elapsed
            for r in runs
            if r.result is not None and r.result.status == RunStatus.COMPLETED
        ]
        middle = median(times) if times else None
        time_rows.append((group, middle, number(middle, "с")))

    legend = " ".join(
        f'<span><i style="background:{color}"></i>{escape(name)}</span>'
        for status, (color, name) in _COLORS.items()
        if status in used
    )
    time_max = max(1, max((value for _, value, _ in time_rows if value is not None), default=0))
    return f"""
<section><h2>Результати запусків за групами</h2>
<p class="legend">{legend}</p>
{"".join(outcome_rows)}</section>
<section><h2>Скільки запланованих завдань виконано</h2>
<p>Смуга показує частку від усіх запланованих завдань у групі.
Графік охоплює запуски з підсумковими даними.</p>
{_meter_chart(completion_rows, 1)}</section>
<section><h2>Медіанний модельний час завершення</h2>
<p>Враховано лише запуски, у яких рушій зафіксував повне завершення.
Тривалість залежить від карти й кількості завдань.</p>
{_meter_chart(time_rows, time_max)}</section>"""


def _rows(runs: list[SuiteRun]) -> str:
    rows = []
    for run in sorted(runs, key=lambda row: row.matched):
        c = run.case
        m = run.result.metrics if run.result else None
        status = _STATUS[run.status]
        expected = _STATUS[c.expected_status.value]
        tasks = f"{m.completed} / {c.planned_tasks}" if m else "—"
        seconds = number(m.elapsed, "с") if m else "—"
        conflicts = str(m.movement_conflicts) if m else "—"
        result = "Пройдено" if run.matched else "Розбіжність"
        css = "ok" if run.matched else "issue"
        details = " ".join(run.differences)
        rows.append(
            f'<tr><th scope="row">{escape(c.scenario.name)}<small>{escape(c.group)}</small></th>'
            f"<td>{escape(status)}<small>Очікувано · {escape(expected)}</small></td>"
            f"<td>{tasks}<small>Очікувано · {c.expected_completed}</small></td>"
            f"<td>{seconds}</td><td>{conflicts}</td>"
            f'<td><span class="{css}">{result}</span><small>{escape(details)}</small></td></tr>'
        )
    return "".join(rows)


def write_report(path: Path, runs: list[SuiteRun]) -> None:
    groups: defaultdict[str, list[SuiteRun]] = defaultdict(list)
    for run in runs:
        groups[run.case.group].append(run)
    matched = sum(run.matched for run in runs)
    completed = sum(run.status == RunStatus.COMPLETED for run in runs)
    headline = "".join(
        f"<div><span>{name}</span><strong>{value}</strong></div>"
        for name, value in (
            ("Запущено сценаріїв", len(runs)),
            ("Повністю завершено", completed),
            ("Пройшли перевірку", matched),
            ("Розбіжностей", len(runs) - matched),
        )
    )
    path.write_text(
        f"""<!doctype html>
<html lang="uk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Звіт про серію симуляцій</title>
<style>
:root{{font:15px/1.5 "Noto Sans",sans-serif;color:#203449;background:#edf3f7}}
*{{box-sizing:border-box}}
body{{max-width:1240px;margin:0 auto;padding:24px}}
header,section{{border-radius:12px;padding:20px 24px;margin:0 0 16px;background:#fff}}
header{{background:#132b41;color:#fff}}
h1,h2{{margin:0 0 12px;line-height:1.25}}
h1{{font-size:clamp(25px,4vw,37px)}}
h2{{font-size:20px;color:#2454a6}}
p{{margin:0 0 12px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}}
.cards div{{padding:10px 12px;background:#234057;border-radius:6px}}
.cards span{{display:block;color:#cde2ea}}
.cards strong{{font-size:27px}}
nav{{margin:14px 0;color:#35556b}}
nav a{{color:#2454a6;margin-right:16px}}
.bar{{display:grid;grid-template-columns:minmax(120px,270px) 1fr 100px;align-items:center;
gap:10px;padding:5px 0}}
.bar strong{{font-variant-numeric:tabular-nums}}
.stack{{display:flex;background:#e7eff3;border-radius:5px;overflow:hidden;height:24px}}
.stack span{{text-align:center;color:#fff;font-size:13px;line-height:24px}}
.legend span{{display:inline-block;margin-right:14px}}
.legend i{{display:inline-block;width:10px;height:10px;margin-right:5px;border-radius:2px}}
meter{{width:100%;height:18px;accent-color:#2454a6}}
.empty-bar{{height:10px;border-radius:5px;background:#e7eff3}}
meter::-webkit-meter-bar{{background:#e7eff3;border:0}}
meter::-webkit-meter-optimum-value{{background:#2454a6}}
meter::-moz-meter-bar{{background:#2454a6}}
table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}
th,td{{text-align:left;padding:8px 9px;border-bottom:1px solid #dce7ec;vertical-align:top}}
thead th{{background:#e7eff3}}
tbody tr:nth-child(even){{background:#f5f8fb}}
small{{display:block;color:#526577;font-weight:normal}}
.ok,.issue{{font-size:13px;font-weight:bold}}
.ok{{color:#4654a4}}.issue{{color:#a92f48}}
@media(max-width:620px){{body{{padding:9px}}header,section{{padding:14px}}
.bar{{grid-template-columns:1fr 90px}}.bar>span:first-child{{grid-column:1/-1}}
.results{{overflow:auto}}}}
@media print{{body{{padding:0}}header,section{{print-color-adjust:exact}}
.bar,tr{{break-inside:avoid}}}}
</style></head>
<body><header><h1>Звіт про серію симуляцій</h1><div class="cards">{headline}</div></header>
<p>Якщо ліміт часу або блокування передбачені тестом, такий результат зараховується.</p>
<nav aria-label="Дані серії">
<a href="#runs">Результат кожного запуску</a>
<a href="suite.json">Підсумок JSON</a>
<a href="runs.csv">Запуски CSV</a><a href="tasks.csv">Завдання CSV</a>
<a href="robots.csv">Роботи CSV</a>
</nav>
{_charts(groups)}
<section class="results" id="runs"><h2>Результат кожного запуску</h2>
<table><thead><tr><th>Сценарій</th><th>Стан</th><th>Завдання</th><th>Модельний час</th>
<th>Конфлікти руху</th><th>Перевірка</th></tr></thead>
<tbody>{_rows(runs)}</tbody></table></section></body></html>
""",
        encoding="utf-8",
    )
