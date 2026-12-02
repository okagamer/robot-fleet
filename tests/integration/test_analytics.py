import json
from pathlib import Path

import pytest

from robot_fleet.analytics.evidence import EVENT_LABELS, prepare
from robot_fleet.analytics.interpretation import candidates, validate
from robot_fleet.analytics.ollama import Model, chat_payload, chat_result, installed_models
from robot_fleet.analytics.report import Report
from robot_fleet.models.events import EventKind
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.scenarios import load_scenario

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "scenario_file",
    ["m5_gui_demo.json", "m3_failure_demo.json", "m4_charging_demo.json"],
)
async def test_evidence_from_real_runs(scenario_file):
    scenario = load_scenario(Path("examples/scenarios") / scenario_file)
    async with SimulationEngine(scenario) as engine:
        result = await engine.run_until_complete(max_sim_time=180)
        assert result.status == RunStatus.COMPLETED
        metrics = result.metrics
        evidence = prepare(scenario.name, engine.snapshot(), result.status, metrics, engine.events)
        facts = evidence.values()
        assert facts["elapsed"] == engine.clock.time == metrics.elapsed
        assert facts["completed"] == metrics.completed
        assert facts["energy"] == pytest.approx(sum(r.energy_consumed for r in metrics.robots))
        assert facts["utilization"] == pytest.approx(100 * metrics.fleet_utilization)
        assert facts["charge_queue"] == pytest.approx(metrics.charger_wait_time)
        assert facts["faults"] == sum(e.kind == EventKind.ROBOT_FAILED for e in engine.events)
        assert facts["reassignments"] == metrics.reassignments
        assert facts["conflicts"] == metrics.movement_conflicts
        assert len(evidence.events) <= 2 * len(EVENT_LABELS)
        assert all(event == engine.events[event.sequence] for event in evidence.events)
        report = Report(evidence)
        assert "Режим статистичного звіту." in report.markdown()
        assert 'lang="uk"' in report.html()
        visible = {fact.id for fact in report.highlights()}
        assert {"completed", "completion_rate", "utilization"} <= visible
        assert not {"waiting", "assigned", "in_progress", "steps", "messages_sent"} & visible
        if scenario_file == "m3_failure_demo.json":
            assert facts["faults"] == 1 and facts["recoveries"] == 1
            assert facts["recovery_delay"] == pytest.approx(9)
            assert {"faults", "reassignments", "recovery_delay"} <= visible
        else:
            assert "Перепризначень завдань не зафіксовано." in report.markdown()
            assert "reassignments" not in visible
        if scenario_file == "m4_charging_demo.json":
            assert facts["charge_sessions"] > 0 and facts["charge_queue"] > 0


async def test_report_keeps_zero_completion_and_pending_work_on_early_stop():
    scenario = load_scenario(Path("examples/scenarios/m5_gui_demo.json"))
    async with SimulationEngine(scenario) as engine:
        result = await engine.run_until_complete(max_sim_time=0.1)
        evidence = prepare(
            scenario.name, engine.snapshot(), result.status, result.metrics, engine.events
        )
    report = Report(evidence)
    visible = {fact.id: fact.value for fact in report.highlights()}
    assert result.status == RunStatus.TIME_LIMIT
    assert visible["completed"] == visible["completion_rate"] == 0
    assert visible["waiting"] == visible["censored"] == 8
    assert "Досягнуто межі часу" in report.markdown()


async def test_schema_grounding_and_private_prompt():
    scenario = load_scenario(Path("examples/scenarios/m5_gui_demo.json"))
    async with SimulationEngine(scenario) as engine:
        evidence = prepare(
            "<img src=https://example.org> PRIVATE",
            engine.snapshot(),
            RunStatus.STEP_LIMIT,
            engine.metrics(),
            engine.events,
        )
    model = Model("qwen3.5:9b", "sha256:example", "Q4_K_M")
    options = candidates(evidence)
    payload = chat_payload(evidence, model, options, {"capabilities": ["completion", "thinking"]})
    assert payload["think"] is False
    assert payload["format"]["additionalProperties"] is False
    assert "PRIVATE" not in payload["messages"][1]["content"]
    assert "<img" not in Report(evidence).html()
    items = [{"id": c.id, "refs": list(c.refs)} for c in options[:2]]

    def wire(items):
        return json.dumps({"items": items})

    response = {"done": True, "model": model.name, "message": {"content": wire(items)}}
    assert chat_result(response, model, options) == options[:2]
    for invalid in (
        "garbage",
        '{"items":[],"items":[]}',
        wire(items[:1]),
        wire([items[0]] * 2),
        wire([items[0], {**items[1], "refs": ["fake"]}]),
        wire([items[0], {**items[1], "text": "Рівно 99 роботів"}]),
    ):
        with pytest.raises(ValueError):
            validate(invalid, options)
    with pytest.raises(ValueError):
        chat_result({**response, "done_reason": "length"}, model, options)
    with pytest.raises(ValueError):
        chat_payload(
            evidence,
            model,
            options,
            {
                "capabilities": ["completion"],
                "remote_host": "ollama.com",
            },
        )


async def test_local_model_discovery_prefers_requested_models():
    local = {"name": "qwen3:14b", "size": 9000, "digest": "first"}
    listing = {
        "models": [
            local,
            {**local, "name": "qwen3.5:9b"},
            {**local, "name": "qwen3:other", "remote_model": "other"},
            {**local, "name": "qwen3:cloud"},
            {**local, "name": "ghost", "size": 0},
        ]
    }
    assert [m.name for m in installed_models(listing)] == ["qwen3.5:9b", "qwen3:14b"]
    assert installed_models({"models": []}) == ()
