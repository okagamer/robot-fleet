"""Verify the M7 design and analyze published M6 observations with the standard library."""

import argparse
import csv
import hashlib
import json
import math
import platform
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from statistics import fmean, stdev
from tempfile import TemporaryDirectory

FLEETS = (3, 5, 10, 20)
PRIMARY = ("baseline", "latency", "loss", "failure")
ROBUSTNESS = ("partition", "combined", "low_battery")
MEASURES = {
    "completion_rate": "fraction",
    "workload_makespan_seconds": "s",
    "average_completion_time": "s",
    "average_waiting_time": "s",
    "fleet_utilization": "fraction",
    "total_distance": "cells",
    "replans": "count",
    "movement_conflicts": "count",
    "observed_recovery_delay": "s",
}
LABELS = {
    "baseline": "Базові умови",
    "latency": "Затримка зв’язку",
    "loss": "Втрата пакетів",
    "failure": "Відмова робота",
}
COLORS = dict(zip(PRIMARY, ("#314d6b", "#258378", "#b45d17", "#923761"), strict=True))


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def write_rows(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def statistics(values):
    return {
        "n": len(values),
        "mean": fmean(values) if values else None,
        "sd": stdev(values) if len(values) > 1 else None,
        "min": min(values, default=None),
        "max": max(values, default=None),
    }


def verify_condition(condition, scenario, folder):
    comm = scenario["config"]["communication"]
    delayed = condition in {"latency", "combined"}
    expected_link = (
        0.5 if delayed else 0,
        0.1 if delayed else 0,
        0.2 if condition in {"loss", "combined"} else 0,
        None,
    )
    if tuple(comm[k] for k in ("latency", "jitter", "packet_loss", "radius")) != expected_link:
        raise ValueError(f"Unexpected transport settings in {folder}")
    expected_battery = 0.25 if condition == "low_battery" else 100
    if any(r["battery"] != expected_battery for r in scenario["robots"]):
        raise ValueError(f"Unexpected initial charge in {folder}")
    faults = [e for e in scenario["scheduled_events"] if e["kind"] != "TASK_ARRIVAL"]
    expected_faults = []
    if condition in {"failure", "combined"}:
        expected_faults = [{"kind": "ROBOT_FAILURE", "at": 120, "robot_id": "r01"}]
    if condition == "partition":
        members = [r["id"] for r in scenario["robots"]]
        expected_faults = [
            {"kind": "LINK_BLOCK", "at": 0, "robot_id": members[a], "peer_id": members[b]}
            for a, b in combinations(range(len(members)), 2)
            if a // 2 != b // 2
        ]
    if faults != expected_faults:
        raise ValueError(f"Unexpected fault schedule in {folder}")


def verify_observations(folder, identity, run, metadata, robots, tasks, planned):
    scenario = metadata["scenario"]
    seed, size = identity["seed"], identity["size"]
    horizon = float(run["horizon_seconds"])
    if not (
        float(run["elapsed"]) == horizon == identity["horizon"] == 600
        and int(run["steps"]) * scenario["config"]["tick_duration"] == horizon
    ):
        raise ValueError(f"Unequal observation window in {folder}")
    if int(run["seed"]) != seed or scenario["config"]["seed"] != seed:
        raise ValueError(f"Wrong paired seed in {folder}")
    if metadata["run_id"] != run["run_id"] or any(
        r["run_id"] != run["run_id"] for r in robots + tasks
    ):
        raise ValueError(f"CSV row belongs to another run in {folder}")
    expected_ids = {r["id"] for r in scenario["robots"]}
    if not (
        len(robots) == len(expected_ids) == size == int(run["robots_total"])
        and {r["robot_id"] for r in robots} == expected_ids
    ):
        raise ValueError(f"Roster differs across tables in {folder}")
    if len(tasks) != len(planned) or {t["task_id"] for t in tasks} != planned:
        raise ValueError(f"Missing or duplicated task in {folder}")
    completed = sum(t["status"] == "COMPLETED" for t in tasks)
    failed = sum(t["status"] == "FAILED" for t in tasks)
    censored = sum(int(t["censored"]) for t in tasks)
    counts = tuple(
        int(run[k]) for k in ("tasks_total", "completed", "failed_tasks", "tasks_censored")
    )
    if counts != (len(tasks), completed, failed, censored) or completed + failed + censored != len(
        tasks
    ):
        raise ValueError(f"Task outcomes differ across tables in {folder}")
    if bool(run["workload_makespan_seconds"]) != (completed == len(tasks)):
        raise ValueError(f"Incorrectly censored makespan in {folder}")


def load_trials(root):
    rows = []
    expected = {
        (group, size, condition, seed)
        for group, sizes, conditions in (
            ("primary", FLEETS, PRIMARY),
            ("robustness", (5,), ROBUSTNESS),
        )
        for size in sizes
        for condition in conditions
        for seed in range(10)
    }
    workload = signature = None
    for metadata_path in sorted(root.glob("*/*/*/*/runtime.json")):
        folder = metadata_path.parent
        runtime = json.loads(metadata_path.read_text())
        identity = runtime["identity"]
        group, size, condition, seed = (identity[k] for k in ("group", "size", "condition", "seed"))
        key = (group, size, condition, seed)
        if key not in expected or folder.relative_to(root) != Path(
            group, f"fleet-{size}", condition, f"seed-{seed:02}"
        ):
            raise ValueError(f"Unexpected or duplicate trial: {folder}")
        expected.remove(key)
        tables = folder / "tables"
        (run,) = read_csv(tables / "runs.csv")
        tasks = read_csv(tables / "tasks.csv")
        robots = read_csv(tables / "robots.csv")
        metadata = json.loads((tables / run["metadata_file"]).read_text())
        scenario = metadata["scenario"]
        arrivals = [
            event for event in scenario["scheduled_events"] if event["kind"] == "TASK_ARRIVAL"
        ]
        inputs = (scenario["grid"], scenario["tasks"], arrivals)
        if workload is not None and workload != inputs:
            raise ValueError(f"Map or task stream differs in {folder}")
        workload = inputs
        if signature is not None and signature != identity["source_sha256"]:
            raise ValueError(f"Mixed simulator versions in {folder}")
        signature = identity["source_sha256"]
        planned = {t["id"] for t in scenario["tasks"]} | {e["task"]["id"] for e in arrivals}
        verify_condition(condition, scenario, folder)
        verify_observations(folder, identity, run, metadata, robots, tasks, planned)
        delays = [event["delay"] for event in metadata["recoveries"]]
        metrics = {
            name: (float(run[name]) if run[name] else None) for name in MEASURES if name in run
        }
        rows.append(
            {
                "group": group,
                "fleet": size,
                "condition": condition,
                "seed": seed,
                "tasks": len(tasks),
                "completed": int(run["completed"]),
                "failed_tasks": int(run["failed_tasks"]),
                "censored": int(run["tasks_censored"]),
                "completed_workloads": int(run["workload_completed"]),
                "recoveries": len(delays),
                "failed_robots": int(run["failed_robots"]),
                "completion_rate": int(run["completed"]) / len(tasks),
                **metrics,
                "observed_recovery_delay": fmean(delays) if delays else None,
                "wall_seconds": runtime["wall_seconds"],
                "trial_directory": str(folder.relative_to(root)),
            }
        )
    if expected:
        raise ValueError(f"Missing {len(expected)} trial(s), including {min(expected)}")
    rows.sort(
        key=lambda r: (
            r["group"],
            r["fleet"],
            (PRIMARY + ROBUSTNESS).index(r["condition"]),
            r["seed"],
        )
    )
    return rows, signature


def summarize(rows):
    groups = defaultdict(list)
    baselines = {}
    for row in rows:
        groups[row["group"], row["fleet"], row["condition"]].append(row)
        if row["condition"] == "baseline":
            baselines[row["fleet"], row["seed"]] = row
    summaries, pairs = [], []
    for (group, fleet, condition), sample in groups.items():
        totals = {
            k: sum(row[k] for row in sample)
            for k in (
                "tasks",
                "completed",
                "failed_tasks",
                "censored",
                "completed_workloads",
                "recoveries",
            )
        }
        header = {"group": group, "fleet": fleet, "condition": condition, "runs": len(sample)}
        for metric, unit in MEASURES.items():
            values = [r[metric] for r in sample if r[metric] is not None]
            summaries.append(
                {**header, "metric": metric, "unit": unit, **statistics(values), **totals}
            )
            if condition != "baseline":
                differences = []
                for row in sample:
                    baseline = baselines[fleet, row["seed"]][metric]
                    if baseline is not None and row[metric] is not None:
                        differences.append(row[metric] - baseline)
                pairs.append({**header, "metric": metric, "unit": unit, **statistics(differences)})
    return summaries, pairs


def figures(directory, summaries, *, pdf=False):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter

    def save(figure, name):
        figure.savefig(directory / f"{name}.png", dpi=180)
        if pdf:
            with matplotlib.rc_context({"pdf.fonttype": 42}):
                figure.savefig(directory / f"{name}.pdf", metadata={"CreationDate": None})
        plt.close(figure)

    lookup = {
        (r["fleet"], r["condition"], r["metric"]): r for r in summaries if r["group"] == "primary"
    }
    panels = [
        (
            "outcomes",
            [
                ("completion_rate", "Виконані завдання", "Частка"),
                ("workload_makespan_seconds", "Час виконання всіх завдань", "Модельні секунди"),
                ("average_completion_time", "Вік завдання при завершенні", "Модельні секунди"),
                ("average_waiting_time", "Спостережений час очікування", "Модельні секунди"),
            ],
        ),
        (
            "operations",
            [
                ("fleet_utilization", "Завантаження флоту", "Частка"),
                ("total_distance", "Сумарний пробіг", "Клітини"),
                ("replans", "Перепланування маршрутів", "Кількість"),
                ("movement_conflicts", "Конфлікти руху", "Кількість"),
            ],
        ),
    ]
    for filename, metrics in panels:
        fig, axes = plt.subplots(2, 2, figsize=(10.2, 7.3))
        for ax, (metric, title, unit) in zip(axes.flat, metrics, strict=True):
            for i, condition in enumerate(PRIMARY):
                series = [lookup[fleet, condition, metric] for fleet in FLEETS]
                x = [j + (i - 1.5) * 0.10 for j, r in enumerate(series) if r["n"]]
                data = [r for r in series if r["n"]]
                ax.errorbar(
                    x,
                    [r["mean"] for r in data],
                    yerr=[r["sd"] or 0 for r in data],
                    fmt=("o", "s", "^", "D")[i],
                    color=COLORS[condition],
                    label=LABELS[condition],
                    capsize=3,
                    markersize=5,
                )
            ax.set(
                xticks=range(4),
                xticklabels=FLEETS,
                xlabel="Роботів у флоті",
                ylabel=unit,
                title=title,
                xlim=(-0.5, 3.5),
            )
            if unit == "Частка":
                ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
            ax.grid(axis="y", alpha=0.23)
            ax.spines[["top", "right"]].set_visible(False)
        handles, labels = axes.flat[0].get_legend_handles_labels()
        fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False)
        fig.text(
            0.5,
            0.015,
            "10 парних запусків на умову. Точки — середні, риски — ±1 вибіркове SD. "
            "Пропуск означає відсутність спостережень.",
            ha="center",
            fontsize=9,
        )
        fig.tight_layout(rect=[0, 0.055, 1, 0.94], h_pad=2)
        save(fig, filename)
    names = ("baseline", *ROBUSTNESS)
    descriptions = (
        "Базові умови",
        "Поділ мережі 2+2+1",
        "Затримка, втрата й відмова",
        "Заряд 0,25%",
    )
    colors = ("#314d6b", "#65588a", "#923761", "#b45d17")
    fig, axes = plt.subplots(1, 2, figsize=(10.4, 3.6), sharey=True)
    for ax, metric, title in zip(
        axes,
        ("completion_rate", "observed_recovery_delay"),
        ("Частка виконаних завдань", "Затримка перепризначення, с"),
        strict=True,
    ):
        for j, (condition, color) in enumerate(zip(names, colors, strict=True)):
            row = next(
                r
                for r in summaries
                if r["fleet"] == 5 and r["condition"] == condition and r["metric"] == metric
            )
            if row["n"]:
                ax.errorbar(
                    row["mean"], j, xerr=row["sd"], fmt="o", capsize=4, markersize=7, color=color
                )
            ax.text(1.01, j, f"n={row['n']}", transform=ax.get_yaxis_transform(), va="center")
        ax.set(yticks=range(4), yticklabels=descriptions, ylim=(3.5, -0.5), title=title)
        ax.grid(axis="x", alpha=0.23)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].set_xlim(-0.05, 1.07)
    axes[0].xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    axes[1].set_xlim(left=0)
    fig.suptitle("Стійкість флоту з п’яти роботів")
    fig.text(
        0.5,
        0.02,
        "Середнє ±1 вибіркове SD. Для затримки враховано лише запуски "
        "зі спостереженим перепризначенням.",
        ha="center",
        fontsize=9,
    )
    fig.tight_layout(rect=[0, 0.08, 0.97, 0.92], w_pad=4)
    save(fig, "robustness")
    return matplotlib.__version__


def analyze(root, output, *, pdf=False):
    rows, signature = load_trials(root)
    summaries, pairs = summarize(rows)
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError(f"Choose a new or empty output directory: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        directory = Path(temp) / "analysis"
        directory.mkdir()
        write_rows(directory / "trials.csv", rows)
        for group in ("primary", "robustness"):
            write_rows(directory / f"{group}.csv", [r for r in summaries if r["group"] == group])
        write_rows(directory / "paired_differences.csv", pairs)
        plot_version = figures(directory, summaries, pdf=pdf)
        manifest = {
            "python": platform.python_version(),
            "matplotlib": plot_version,
            "runs": len(rows),
            "simulation_source_sha256": signature,
            "analysis_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "matrix": {
                "primary": 160,
                "robustness": 30,
                "seeds": list(range(10)),
                "horizon_seconds": 600,
            },
            "sum_of_concurrent_trial_wall_seconds": math.fsum(row["wall_seconds"] for row in rows),
            "csv_sha256": {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(directory.glob("*.csv"))
            },
        }
        (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        directory.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pdf", action="store_true", help="also export vector figures for print")
    args = parser.parse_args()
    analyze(args.study, args.output, pdf=args.pdf)
