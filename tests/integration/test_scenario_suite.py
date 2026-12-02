import csv
import json
from collections import Counter

import pytest

from robot_fleet.simulation.scenario_suite import run_suite


@pytest.mark.asyncio
async def test_suite_reports_expected_limits_and_writes_matching_csv(tmp_path):
    output = tmp_path / "звіт із пробілами"
    progress = []
    active_at_first_completion = []
    active = set()

    def on_frame(case, snapshot):
        active.add(case.path)

    def on_progress(done, total, run):
        if not progress:
            active_at_first_completion.extend(active)
        progress.append((done, total))

    runs = await run_suite(
        "limits",
        output,
        on_progress,
        jobs=3,
        monitor=on_frame,
    )
    assert len(active_at_first_completion) == 3
    assert progress == [(n, 11) for n in range(1, 12)]
    assert all(run.matched for run in runs)
    assert Counter(run.status for run in runs) == {"TIME_LIMIT": 8, "BLOCKED": 3}

    summary = json.loads((output / "suite.json").read_text())
    assert summary["scenarios"] == summary["matched"] == 11
    html = (output / "report.html").read_text()
    assert html.count('class="ok">Пройдено</span>') == 11
    assert "Пройшли перевірку" in html
    assert "Медіанний модельний час завершення" in html
    assert "немає даних" in html
    assert "<meter " in html
    with (output / "runs.csv").open() as csv_file:
        rows = {row["run_id"]: row for row in csv.DictReader(csv_file)}
    assert len(rows) == 11
    for entry in summary["runs"]:
        row = rows[entry["run_id"]]
        assert int(row["completed"]) == entry["completed"]
        assert int(row["tasks_planned"]) == entry["planned_tasks"]
        assert (output / row["metadata_file"]).is_file()


@pytest.mark.asyncio
async def test_suite_publishes_report_even_if_outcome_differs(tmp_path, monkeypatch):
    from dataclasses import replace

    from robot_fleet.simulation import scenario_suite

    original = scenario_suite._cases("logistics")[0]
    wrong = replace(original, expected_completed=original.expected_completed + 1)
    monkeypatch.setattr(scenario_suite, "_cases", lambda _: (wrong,))
    output = tmp_path / "mismatch"
    (run,) = await run_suite("logistics", output)
    assert run.status == "COMPLETED" and not run.matched
    assert any("Виконані завдання" in reason for reason in run.differences)
    assert "Розбіжність" in (output / "report.html").read_text()
