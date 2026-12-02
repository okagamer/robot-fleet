"""Compare two allocation rules on every demonstration case, keeping admission unchanged."""
import asyncio
import csv
from dataclasses import asdict, replace
from pathlib import Path

from robot_fleet.models.config import BidWeights
from robot_fleet.simulation.engine import SimulationEngine
from robot_fleet.simulation.scenario_suite import _cases

DEST = Path(__file__).with_name("paired.csv")


async def main():
    rows = []
    for case in _cases("demonstrations"):
        scenario = case.scenario
        cfg = scenario.config
        for rule, weights in (("weighted", cfg.auction.weights),
                              ("nearest_feasible", BidWeights(distance=1, energy=0, workload=0))):
            auction = replace(cfg.auction, weights=weights)
            run = replace(scenario, config=replace(cfg, auction=auction))
            async with SimulationEngine(run, record_traffic=False) as engine:
                result = await engine.run_until_complete(max_sim_time=case.horizon)
                engine.assert_invariants()
            m = result.metrics
            rows.append(dict(case=case.path, name=scenario.name, rule=rule, seed=cfg.seed,
                             horizon=case.horizon, **asdict(weights), status=result.status.value,
                             completed=m.completed, planned=case.planned_tasks, elapsed=m.elapsed,
                             makespan=m.makespan, fleet_distance=m.total_distance,
                             conflicts=m.movement_conflicts))
    temp = DEST.with_suffix(".tmp")
    with temp.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(DEST)


if __name__ == "__main__":
    asyncio.run(main())
