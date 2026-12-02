"""Paired comparison of execution authority. Run with the project's Python environment."""

import asyncio
import csv
import hashlib
import json
from collections import defaultdict
from copy import copy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from robot_fleet.models import EventKind, TaskState
from robot_fleet.simulation.engine import SimulationEngine
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenario_suite import LIBRARY, _cases
from robot_fleet.task_allocation.ownership import OwnershipNode
from robot_fleet.task_allocation.records import LeaseCertificate, OwnershipRecord

HERE = Path(__file__).resolve().parent
CONDITIONS = (("normal", 0), ("loss10", 0.1), ("loss20", 0.2), ("loss30", 0.3), ("failure", 0))
FAIL_AT = 5.0


class DirectContract(OwnershipNode):
    """Winner's acceptance and completion notifications suffice. No remote votes or grants."""

    @property
    def quorum(self):
        # Shared record decoder accepts the signer's own acknowledgement.
        return 1

    async def _accept_received(self, message, payload):
        p = payload.proposal
        if message.sender_id != p.owner_id or self.clock.time >= p.accept_by:
            return
        if p.task_id not in self._records:
            return
        # The inherited candidate filter runs before the winner emits its acceptance.
        # A local receipt uses the simulator's ordinary work record and expiry timer.
        receipt = LeaseCertificate(p, (p.owner_id,))
        self._merge(
            OwnershipRecord(
                p.task_id, p.epoch, TaskState.ASSIGNED, p.owner_id, receipt, self.clock.time
            )
        )
        if p.owner_id == self.robot.id:
            self._offers.pop(p.task_id, None)
            self._renewals.pop(p.task_id, None)

    async def _terminal_received(self, message, intent):
        p = intent.certificate.proposal
        if message.sender_id != p.owner_id or p.task_id not in self._records:
            return
        self._merge(
            OwnershipRecord(
                p.task_id,
                p.epoch + 1,
                intent.status,
                p.owner_id,
                intent.certificate,
                intent.issued_at,
                terminal_voters=(p.owner_id,),
            )
        )
        self._pending_terminal.pop(p.task_id, None)


class ObservedEngine(SimulationEngine):
    """Read-only observers of local rights at phase boundaries and immediately before failure."""

    def __init__(self, scenario):
        self.overlaps = set()
        self.terminal_overlaps = set()
        self.at_failure = []
        super().__init__(scenario, record_traffic=False)

    async def _phase(self, phase):
        await super()._phase(phase)
        self.sample_rights()

    def sample_rights(self):
        active = defaultdict(list)
        terminal = set()
        for robot, agent in self.agents.items():
            for task, record in agent.ownership.ownership.items():
                if record.status in {TaskState.COMPLETED, TaskState.FAILED}:
                    terminal.add(task)
                if agent.ownership.owns(task):
                    active[task].append(robot)
        for task, owners in active.items():
            if len(owners) > 1:
                self.overlaps.add((self.clock.ticks, task, tuple(sorted(owners))))
            if task in terminal:
                self.terminal_overlaps.add((self.clock.ticks, task, tuple(sorted(owners))))

    def assert_invariants(self):
        try:
            super().assert_invariants()
        except RuntimeError as err:
            if str(err) != "split-brain or terminal task execution":
                raise
            self.sample_rights()
            # This is a measured outcome. Verify every remaining production check,
            # including fleet-wide occupancy and charger capacity, on identical state.
            view = copy(self)
            for robot, agent in self.agents.items():
                view._agents = {robot: agent}
                SimulationEngine.assert_invariants(view)

    def _apply_action(self, action):
        if action.kind == ActionKind.ROBOT_FAILURE:
            node = self.agents[action.robot_id].ownership
            self.at_failure = [t for t in node.tasks if node.owns(t)]
        super()._apply_action(action)


async def measure(case, condition, loss, seed, method):
    sc = case.scenario
    actions = sc.scheduled_events
    if condition == "failure":
        actions = tuple(
            sorted(
                (*actions, ScheduledAction(FAIL_AT, ActionKind.ROBOT_FAILURE, "r1")),
                key=lambda a: a.at,
            )
        )
    cfg = replace(
        sc.config, seed=seed, communication=replace(sc.config.communication, packet_loss=loss)
    )
    scenario = replace(sc, config=cfg, scheduled_events=actions)
    node_type = OwnershipNode if method == "quorum" else DirectContract
    with patch("robot_fleet.agents.robot_agent.OwnershipNode", node_type):
        engine = ObservedEngine(scenario)
    async with engine:
        result = await engine.run_until_complete(max_sim_time=case.horizon)
        selected = {EventKind.TASK_ASSIGNED, EventKind.TASK_COMPLETED, EventKind.ROBOT_FAILED}
        events = [
            dict(t=e.timestamp, kind=e.kind.value, robot=e.robot_id, task=e.task_id)
            for e in engine.events
            if e.kind in selected
        ]
        counts = engine.network.statistics
        tasks = [
            dict(task=t.id, state=t.status.value, completed_at=t.completed_at)
            for t in engine.snapshot().tasks
        ]
        m = result.metrics
        key = f"{Path(case.path).stem}-{condition}-{seed}-{method}"
        assigned = [
            e["t"]
            for e in events
            if e["kind"] == "TASK_ASSIGNED"
            and e["robot"] != "r1"
            and e["task"] in engine.at_failure
            and e["t"] >= FAIL_AT
        ]
        done = [
            t["completed_at"]
            for t in tasks
            if t["task"] in engine.at_failure and t["state"] == "COMPLETED"
        ]
        row = dict(
            key=key,
            case=case.path,
            method=method,
            condition=condition,
            seed=seed,
            loss=loss,
            horizon=case.horizon,
            status=result.status.value,
            elapsed=m.elapsed,
            planned=case.planned_tasks,
            completed=m.completed,
            full_time=m.makespan if m.completed == case.planned_tasks else None,
            conflict_task_ticks=len({(tick, t) for tick, t, _ in engine.overlaps}),
            terminal_task_ticks=len({(tick, t) for tick, t, _ in engine.terminal_overlaps}),
            sent=counts.get(EventKind.MESSAGE_SENT, 0),
            delivered=counts.get(EventKind.MESSAGE_DELIVERED, 0),
            dropped=counts.get(EventKind.MESSAGE_DROPPED, 0),
            interrupted=len(engine.at_failure),
            reassignment_delay=round(min(assigned) - FAIL_AT, 4) if assigned else None,
            completion_delay=round(min(done) - FAIL_AT, 4) if done else None,
        )
        assert len(engine.at_failure) <= 1
        trace = dict(
            key=key,
            source_sha256=hashlib.sha256((LIBRARY / case.path).read_bytes()).hexdigest(),
            terminal_overlaps=sorted(engine.terminal_overlaps),
            overlaps=sorted(engine.overlaps),
            interrupted=engine.at_failure,
            tasks=tasks,
            events=events,
        )
        return row, trace


async def main():
    rows, traces = [], []
    for case in _cases("logistics"):
        for condition, loss in CONDITIONS:
            for seed in range(3 if loss else 1):
                for method in ("quorum", "contract"):
                    row, trace = await measure(case, condition, loss, seed, method)
                    rows.append(row)
                    traces.append(trace)
        print(case.path, len(rows), flush=True)
    assert len(rows) == 88
    with (HERE / "trials.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    (HERE / "observations.jsonl").write_text(
        "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in traces)
    )


if __name__ == "__main__":
    asyncio.run(main())
