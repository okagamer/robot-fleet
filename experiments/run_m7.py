"""Run the fixed fleet-size and fault experiment. Each trial publishes its CSVs and provenance atomically."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from importlib.metadata import version
from itertools import combinations
from pathlib import Path

from robot_fleet.simulation.csv_export import output_directory
from robot_fleet.simulation.export import write_json
from robot_fleet.simulation.inputs import ActionKind, ScheduledAction
from robot_fleet.simulation.scenarios import Scenario, load_scenario, save_scenario

ROOT = Path(__file__).resolve().parents[1]
PRESETS = ROOT / "examples/scenarios/m7"
SIZES = (3, 5, 10, 20)
CONDITIONS = ("baseline", "latency", "loss", "failure")
STRESS = ("partition", "combined", "low_battery")
HORIZON = 600
SEEDS = range(10)


@dataclass(frozen=True)
class Trial:
    size: int
    condition: str
    seed: int

    @property
    def group(self) -> str:
        return "robustness" if self.condition in STRESS else "primary"

    @property
    def path(self) -> Path:
        return Path(self.group, f"fleet-{self.size}", self.condition, f"seed-{self.seed:02}")


def design() -> list[Trial]:
    return [
        trial
        for seed in SEEDS
        for trial in (
            *(Trial(size, cond, seed) for cond in CONDITIONS for size in reversed(SIZES)),
            *(Trial(5, cond, seed) for cond in STRESS),
        )
    ]


def prepare(trial: Trial, base: Scenario) -> tuple[Scenario, str]:
    if trial.condition == "partition":
        # In a five-member fleet the groups 2+2+1 all lack the three votes required.
        groups = {robot.id: i // 2 for i, robot in enumerate(base.robots)}
        blocks = tuple(
            ScheduledAction(0, ActionKind.LINK_BLOCK, left, right)
            for left, right in combinations(groups, 2)
            if groups[left] != groups[right]
        )
        return replace(base, scheduled_events=base.scheduled_events + blocks), "baseline"
    if trial.condition == "combined":
        comm = replace(base.config.communication, latency=0.5, jitter=0.1, packet_loss=0.2)
        return replace(base, config=replace(base.config, communication=comm)), "failure"
    if trial.condition == "low_battery":
        return replace(
            base, robots=tuple(replace(r, battery=0.25) for r in base.robots)
        ), "baseline"
    return base, trial.condition


def fingerprint() -> str:
    digest = hashlib.sha256()
    files = [
        Path(__file__).resolve(),
        ROOT / "pyproject.toml",
        *PRESETS.glob("*.json"),
        *(ROOT / "src/robot_fleet").rglob("*.py"),
    ]
    for path in sorted(files):
        digest.update(str(path.relative_to(ROOT)).encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def machine() -> dict[str, object]:
    cpu = platform.processor() or platform.machine()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        cpu = next(
            (
                line.partition(":")[2].strip()
                for line in cpuinfo.read_text().splitlines()
                if line.startswith("model name")
            ),
            cpu,
        )
    return {
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "platform": platform.platform(),
        "installed_ram_bytes": os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"),
        "python": platform.python_version(),
        "robot_fleet": version("robot-fleet"),
    }


def execute(trial: Trial, output: Path, signature: str, hardware: dict, jobs: int) -> None:
    destination = output / trial.path
    identity = {
        "source_sha256": signature,
        "python": hardware["python"],
        "group": trial.group,
        "size": trial.size,
        "condition": trial.condition,
        "seed": trial.seed,
        "horizon": HORIZON,
    }
    receipt = destination / "runtime.json"
    if receipt.exists():
        previous = json.loads(receipt.read_text())
        if previous["identity"] != identity:
            raise ValueError(
                f"Study inputs differ from {receipt}. Choose a fresh output directory."
            )
        return
    with output_directory(destination) as staging:
        scenario, condition = prepare(trial, load_scenario(PRESETS / f"fleet-{trial.size}.json"))
        path = staging / "input.json"
        save_scenario(scenario, path)
        args = [
            sys.executable,
            "-m",
            "robot_fleet",
            "experiment",
            str(path),
            "--seeds",
            str(trial.seed),
            "--conditions",
            condition,
            "--horizon",
            str(HORIZON),
            "--output",
            str(staging / "tables"),
        ]
        if condition == "failure":
            args += ["--failure-robot", "r01", "--failure-at", "120"]
        start = time.perf_counter()
        result = subprocess.run(args, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(f"{trial.path}: {result.stderr}")
        write_json(
            staging / "runtime.json",
            {
                "identity": identity,
                "wall_seconds": time.perf_counter() - start,
                "machine": hardware,
                "concurrent_workers": jobs,
            },
        )
        path.unlink()  # The M6 metadata contains the resolved scenario, including injected faults.


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    signature, hardware = fingerprint(), machine()
    trials = design()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {
            pool.submit(execute, t, args.output, signature, hardware, args.jobs): t for t in trials
        }
        for index, future in enumerate(as_completed(pending), 1):
            future.result()
            print(f"{index}/{len(trials)} {pending[future].path}", flush=True)


if __name__ == "__main__":
    main()
