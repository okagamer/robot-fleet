from dataclasses import replace

import pytest

from experiments.analyze_m7 import MEASURES, load_trials, summarize
from experiments.run_m7 import PRESETS, SIZES, Trial, design, prepare
from robot_fleet.simulation.engine import SimulationEngine
from robot_fleet.simulation.inputs import ActionKind
from robot_fleet.simulation.scenarios import load_scenario


def test_paired_design_uses_nested_rosters_and_common_workload():
    trials = design()
    assert len({trial.path for trial in trials}) == len(trials) == 190
    assert sum(t.group == "primary" for t in trials) == 160
    reference = load_scenario(PRESETS / "fleet-20.json")
    assert len(reference.grid.chargers) >= 20
    for size in SIZES:
        small = load_scenario(PRESETS / f"fleet-{size}.json")
        assert small.robots == reference.robots[:size]
        assert small.grid == reference.grid and small.config == reference.config
        assert (
            small.tasks == reference.tasks and small.scheduled_events == reference.scheduled_events
        )
        assert {t.seed for t in trials if t.size == size and t.condition == "failure"} == set(
            range(10)
        )


def test_stress_cases_change_only_registered_factors():
    base = load_scenario(PRESETS / "fleet-5.json")
    partition, _ = prepare(Trial(5, "partition", 0), base)
    blocks = [e for e in partition.scheduled_events if e.kind == ActionKind.LINK_BLOCK]
    assert len(blocks) == 8
    blocked = {(e.robot_id, e.peer_id) for e in blocks}
    assert all(
        sum((min(a.id, b.id), max(a.id, b.id)) not in blocked for b in base.robots) < 3
        for a in base.robots
    )
    combined, condition = prepare(Trial(5, "combined", 0), base)
    assert condition == "failure"
    assert combined.config.communication.packet_loss == 0.2
    assert combined.config.communication.latency == 0.5
    assert combined.tasks == base.tasks and combined.scheduled_events == base.scheduled_events
    low, _ = prepare(Trial(5, "low_battery", 0), base)
    assert all(r.battery == 0.25 for r in low.robots)
    assert replace(low, robots=base.robots) == base


@pytest.mark.asyncio
async def test_experiment_traffic_counters_match_full_journal_after_reset():
    base = load_scenario(PRESETS / "fleet-3.json")
    scenario = replace(
        base,
        config=replace(
            base.config,
            communication=replace(base.config.communication, packet_loss=0.2, latency=0.5),
        ),
    )
    async with (
        SimulationEngine(scenario) as full,
        SimulationEngine(scenario, record_traffic=False) as compact,
    ):
        for _ in range(2):
            for _ in range(12):
                await full.step()
                await compact.step()
            assert full.snapshot() == compact.snapshot()
            assert full.metrics() == compact.metrics()
            assert compact.metrics().messages_dropped > 0 and len(compact.events) < len(full.events)
            await full.reset()
            await compact.reset()


def test_analysis_pairs_seeds_and_preserves_missing_completion_times(tmp_path):
    def row(condition, seed, time):
        return {
            **dict.fromkeys(MEASURES),
            "group": "primary",
            "fleet": 3,
            "condition": condition,
            "seed": seed,
            "tasks": 1,
            "completed": int(time is not None),
            "failed_tasks": 0,
            "censored": int(time is None),
            "completed_workloads": int(time is not None),
            "recoveries": 0,
            "workload_makespan_seconds": time,
        }

    rows = [
        row("baseline", 2, 10),
        row("failure", 1, None),
        row("failure", 2, 14),
        row("baseline", 1, 2),
    ]
    summaries, pairs = summarize(rows)
    pair = next(r for r in pairs if r["metric"] == "workload_makespan_seconds")
    assert pair["n"] == 1 and pair["mean"] == 4 and pair["sd"] is None
    case = next(
        r
        for r in summaries
        if r["metric"] == "workload_makespan_seconds" and r["condition"] == "failure"
    )
    assert case["runs"] == 2 and case["completed_workloads"] == case["censored"] == 1
    with pytest.raises(ValueError, match="Missing 190 trial"):
        load_trials(tmp_path)
