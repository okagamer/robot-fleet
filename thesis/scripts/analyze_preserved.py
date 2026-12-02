"""Build thesis figures and traceable aggregates from archived runs."""

import argparse
import csv
import hashlib
import json
import os
from collections import Counter
from pathlib import Path
from statistics import mean, median, stdev
from tempfile import gettempdir

os.environ.setdefault("MPLCONFIGDIR", str(Path(gettempdir()) / "robot-fleet-thesis-mpl"))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

ROOT = Path(__file__).resolve().parents[2]
FIGURES = ROOT / "thesis/diagrams/figures"
M7 = ROOT / "dist/m7/analysis/trials.csv"
SERIAL = ROOT / "results/fleet-suite-20261128-134936-e3b074"
PARALLEL = ROOT / "results/fleet-parallel.qOF3gT"
SIZES = (3, 5, 10, 20)
BLUE, ORANGE, TEAL = "#2662a1", "#b65134", "#268173"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11.2, "axes.titlesize": 11.2, "legend.fontsize": 11.2})


def save_figure(fig, name, directory):
    for extension in ("pdf", "png"):
        fig.savefig(directory / f"{name}.{extension}", dpi=230, bbox_inches="tight")
    plt.close(fig)


def reference_series(rows, fleet, condition):
    return {int(r["seed"]): r for r in rows
            if int(r["fleet"]) == fleet and r["condition"] == condition}


def analyze(serial=SERIAL, parallel=PARALLEL, output=FIGURES):
    output.mkdir(parents=True, exist_ok=True)
    with M7.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 190
    metric = "workload_makespan_seconds"
    effects = {}
    fig, ax = plt.subplots(figsize=(6.7, 3.0), layout="constrained")
    for cond, color, marker, label, offset in [
        ("latency", BLUE, "o", "Затримка 0,5 ± 0,1 с", -0.12),
        ("loss", ORANGE, "s", "Втрати копій, p = 0,20", 0.12),
    ]:
        effects[cond] = {}
        for i, fleet in enumerate(SIZES):
            base, other = (reference_series(rows, fleet, c) for c in ("baseline", cond))
            assert set(base) == set(other) == set(range(10))
            delta = [float(other[s][metric]) - float(base[s][metric]) for s in sorted(base)]
            effects[cond][fleet] = dict(n=len(delta), mean=mean(delta), sd=stdev(delta),
                                          min=min(delta), max=max(delta))
            ax.plot([i + offset] * len(delta), delta, ".", color=color, alpha=0.26)
            ax.errorbar(i + offset, mean(delta), yerr=stdev(delta), fmt=marker,
                        capsize=4, color=color, label=label if i == 0 else None)
    ax.axhline(0, color="#536578", lw=0.9, linestyle="--")
    ax.set(xticks=range(len(SIZES)), xticklabels=SIZES, xlabel="Роботів у флоті",
           ylabel="Різниця часу до завершення, с")
    ax.grid(axis="y", alpha=0.2)
    ax.legend(loc="upper left", frameon=False)
    save_figure(fig, "m7-paired", output)

    rows_by_size = [reference_series(rows, fleet, "baseline") for fleet in SIZES]
    base_distance = [mean(float(r["total_distance"]) for r in group.values())
                     for group in rows_by_size]
    base_util = [100 * mean(float(r["fleet_utilization"]) for r in group.values())
                 for group in rows_by_size]
    median_wall = [median(float(r["wall_seconds"]) for r in group.values())
                   for group in rows_by_size]
    fig, axes = plt.subplots(1, 3, figsize=(6.8, 3.25), layout="constrained")
    for ax, values, name, color in zip(
            axes, (base_util, base_distance, median_wall),
            ("Завантаженість, %", "Пробіг, клітин", "Реальний час, с"),
            (BLUE, TEAL, ORANGE), strict=True):
        ax.barh(range(len(SIZES)), values, color=color, height=.65)
        ax.set_yticks(range(len(SIZES)), SIZES)
        ax.invert_yaxis()
        ax.set_xlim(0, max(values) * 1.60)
        ax.set(title=name, ylabel="Роботів" if ax is axes[0] else None)
        for idx, value in enumerate(values):
            ax.annotate(f"{value:.1f}".replace(".", ","), (value, idx), xytext=(3, 0), textcoords="offset points", va="center")
        ax.grid(axis="x", alpha=0.18)
    save_figure(fig, "m7-fleet", output)

    trial = ROOT / "dist/m7/primary/fleet-5"
    failure_trace = {}
    failure_dir = trial / "failure/seed-00"
    metadata = json.loads((failure_dir / "tables/metadata/run-0001.json").read_text())
    fault = next(event for event in metadata["scenario"]["scheduled_events"]
                 if event["kind"] == "ROBOT_FAILURE")
    horizon = json.loads((failure_dir / "runtime.json").read_text())["identity"]["horizon"]
    fig, ax = plt.subplots(figsize=(6.7, 3.5), layout="constrained")
    for status, color, offset, label in [
        ("baseline", TEAL, -0.16, "Штатний запуск"),
        ("failure", ORANGE, 0.16, "Запуск із відмовою"),
    ]:
        path = trial / status / "seed-00/tables/tasks.csv"
        with path.open(newline="", encoding="utf-8") as handle:
            tasks = list(csv.DictReader(handle))
        failure_trace[status] = dict(path=str(path.relative_to(ROOT)), tasks=tasks)
        for i, task in enumerate(tasks):
            stop = float(task["completed_at"]) if task["completed_at"] else horizon
            start = float(task["created_at"])
            y = i + offset
            ax.hlines(y, start, stop, color=color, linestyle="solid" if task["completed_at"]
                      else "dashed", lw=1.7, label=label if i == 0 else None)
            ax.scatter([start], [y], color=color, marker="|", s=46)
            ax.scatter([stop], [y], color=color, marker=("o" if status == "baseline" else "s") if task["completed_at"] else ">", s=23)
        ax.set_yticks(range(len(tasks)), [task["task_id"] for task in tasks])
    reassigned = failure_trace["failure"]["tasks"][0]
    assert reassigned["task_id"] == "t01" and int(reassigned["attempts"]) == 2
    ax.axvline(fault["at"], color="#536578", lw=1, linestyle=":",
               label=f'Відмова {fault["robot_id"]}')
    ax.scatter([float(reassigned["assigned_at"])], [0.16], color=ORANGE, marker="D",
               s=32, label="Друге призначення t01")
    ax.set_xlim(-8, horizon + 20)
    ax.invert_yaxis()
    ax.set_xlabel("Модельний час, с")
    ax.grid(axis="x", alpha=0.18)
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1.01), frameon=False, ncols=2, fontsize=11.2)
    save_figure(fig, "m7-failure-trace", output)

    suite = json.loads((parallel / "suite.json").read_text(encoding="utf-8"))
    runs = suite["runs"]
    groups = list(dict.fromkeys(row["group"] for row in runs))
    grouped = {g: [r for r in runs if r["group"] == g] for g in groups}
    labels = [g.replace("Заряджання, відмови й нові завдання", "Змішані демонстрації")
              for g in groups]
    statuses = Counter(r["status"] for r in runs)
    group_summary = {}
    fig, (ax, ax_task) = plt.subplots(1, 2, figsize=(6.8, 4.45), sharey=True,
                                     gridspec_kw={"width_ratios": [1, 1]}, layout="constrained")
    offsets = [0] * len(groups)
    for status, label, color in [("COMPLETED", "Завершено", TEAL),
                                 ("TIME_LIMIT", "Ліміт часу", BLUE),
                                 ("BLOCKED", "Блокування", ORANGE)]:
        counts = [sum(r["status"] == status for r in grouped[g]) for g in groups]
        ax.barh(labels, counts, left=offsets, label=label, color=color,
                hatch={"COMPLETED": "", "TIME_LIMIT": "///", "BLOCKED": "xx"}[status],
                edgecolor="#292929", linewidth=.5)
        offsets = [n + m for n, m in zip(offsets, counts, strict=True)]
    for g in groups:
        rr = grouped[g]
        completed = sum(r["completed"] for r in rr)
        planned = sum(r["planned_tasks"] for r in rr)
        finished = [r["elapsed"] for r in rr if r["status"] == "COMPLETED"]
        group_summary[g] = dict(statuses=Counter(r["status"] for r in rr),
                               completed=completed, planned=planned,
                               median_elapsed=median(finished) if finished else None,
                               conflicts=sum(r["movement_conflicts"] for r in rr),
                               charging_sessions=sum(r["charging_sessions"] for r in rr),
                               reassignments=sum(r["reassignments"] for r in rr))
    fractions = [100 * group_summary[g]["completed"] / group_summary[g]["planned"] for g in groups]
    ax_task.barh(labels, fractions, color=BLUE)
    ax_task.set_xlim(0, 105)
    for label, frac, g in zip(labels, fractions, groups, strict=True):
        detail = group_summary[g]
        ax_task.text(102, label, f'{detail["completed"]}/{detail["planned"]}', va="center", ha="right", bbox=dict(facecolor="white", edgecolor="none", pad=0.8))
    ax.invert_yaxis()
    ax.xaxis.set_major_locator(MaxNLocator(nbins=4, integer=True))
    ax.set(xlabel="Кількість сценаріїв")
    ax_task.set(xlabel="Виконано, %")
    fig.legend(*ax.get_legend_handles_labels(), loc="outside lower center", frameon=False, ncols=3)
    for item in (ax, ax_task):
        item.grid(axis="x", alpha=0.2)
    save_figure(fig, "suite-outcomes", output)

    fig, ax = plt.subplots(figsize=(6.75, 4.2), layout="constrained")
    for i, g in enumerate(groups[:-1]):
        times = [r["elapsed"] for r in grouped[g] if r["status"] == "COMPLETED"]
        ax.scatter(times, [i] * len(times), color=BLUE, alpha=0.48)
        ax.scatter([median(times)], [i], color=ORANGE, marker="D", label="Медіана" if i == 0 else "")
    ax.set(yticks=range(len(groups) - 1), yticklabels=labels[:-1],
           xlabel="Модельний час повного завершення, с")
    ax.invert_yaxis()
    ax.grid(axis="x", alpha=0.2)
    fig.legend(*ax.get_legend_handles_labels(), frameon=False, loc="outside upper right")
    save_figure(fig, "suite-completion-time", output)

    comparable = ["report.html", "suite.json", "runs.csv", "tasks.csv", "robots.csv"]
    comparable += sorted(str(p.relative_to(parallel))
                         for p in (parallel / "metadata").glob("*.json"))
    hashes = {}
    for rel in comparable:
        raw = (parallel / rel).read_bytes()
        assert raw == (serial / rel).read_bytes(), rel
        hashes[rel] = hashlib.sha256(raw).hexdigest()
    assert len(hashes) == 105
    completed = sum(r["completed"] for r in runs)
    planned = sum(r["planned_tasks"] for r in runs)
    assert (suite["matched"], completed, planned) == (100, 638, 667)
    stat = {
        "m7_source": str(M7.relative_to(ROOT)),
        "m7_sha256": hashlib.sha256(M7.read_bytes()).hexdigest(),
        "m7_paired": effects,
        "m7_baseline": dict(sizes=SIZES, distance=base_distance, utilization_pct=base_util,
                            median_wall_seconds=median_wall),
        "m7_failure_trace": failure_trace,
        "suite_sources": [os.path.relpath(p, ROOT) for p in (serial, parallel)],
        "suite_statuses": statuses,
        "suite_groups": group_summary,
        "suite_totals": dict(matched=suite["matched"], completed=completed, planned=planned),
        "suite_equal_files_sha256": hashes,
    }
    (output / "experiment-values.json").write_text(
        json.dumps(stat, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", type=Path, default=SERIAL)
    parser.add_argument("--parallel", type=Path, default=PARALLEL)
    parser.add_argument("--output", type=Path, default=FIGURES)
    args = parser.parse_args()
    analyze(args.serial.resolve(), args.parallel.resolve(), args.output.resolve())
