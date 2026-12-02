import json
from pathlib import Path

import pytest

from robot_fleet.gui.scenario_catalog import EXPECTATIONS
from robot_fleet.simulation.engine import RunStatus, SimulationEngine
from robot_fleet.simulation.inputs import ActionKind
from robot_fleet.simulation.scenarios import load_scenario

LIBRARY = Path("src/robot_fleet/gui/scenarios")
PRESETS = sorted(LIBRARY.glob("*/*.json"))
REGRESSION = LIBRARY / "regression"
CASES = json.loads(EXPECTATIONS.read_text("utf-8"))


def test_scenario_catalog_has_100_unique_entries():
    listed = [REGRESSION / case["path"] for case in CASES]
    assert len(PRESETS) == 12 and len(listed) == 88
    assert len(set(listed)) == len(listed)
    assert set(listed) == set(REGRESSION.glob("*/*.json"))
    names = {load_scenario(path).name for path in [*PRESETS, *listed]}
    assert len(names) == 100


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PRESETS, ids=lambda path: path.stem)
async def test_packaged_scenario_finishes_all_tasks(path):
    scenario = load_scenario(path)
    expected = len(scenario.tasks) + sum(
        event.kind == ActionKind.TASK_ARRIVAL for event in scenario.scheduled_events
    )
    assert scenario.config.motion.enabled and scenario.grid.obstacles
    async with SimulationEngine(scenario, record_traffic=False) as engine:
        result = await engine.run_until_complete(max_sim_time=90)
    assert result.status == RunStatus.COMPLETED
    assert result.metrics.completed == result.metrics.tasks_total == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["path"])
async def test_regression_scenario_matches_expected_outcome(case):
    scenario = load_scenario(REGRESSION / case["path"])
    async with SimulationEngine(scenario, record_traffic=False) as engine:
        result = await engine.run_until_complete(max_sim_time=case["max_time"])
        engine.assert_invariants()
    assert result.status == RunStatus(case["status"])
    assert result.metrics.completed == case["completed"]
    assert result.metrics.tasks_total == case["total"]
    if "charges" in case:
        assert result.metrics.charging_sessions == case["charges"]
    if "reassignments" in case:
        assert result.metrics.reassignments == case["reassignments"]
