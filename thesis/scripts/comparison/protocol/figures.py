"""Audit per-run evidence, aggregate paired observations, and export print figures."""

import csv
import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[2] / "diagrams/figures"
ARMS = ("normal", "loss10", "loss20", "loss30", "failure")
LABELS = ("Штатні", "10 %", "20 %", "30 %", "Відмова")
plt.rcParams.update({"font.size": 11.1, "font.family": "DejaVu Sans"})


def save(fig, name):
    for suffix in ("pdf", "png"):
        fig.savefig(OUT / f"{name}.{suffix}", dpi=230, bbox_inches="tight")
    plt.close(fig)


def total(rows, column):
    return sum(int(row[column]) for row in rows)


def main():
    with (HERE / "trials.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    logs = {
        t["key"]: t for t in map(json.loads, (HERE / "observations.jsonl").read_text().splitlines())
    }
    assert len(rows) == len(logs) == 88
    for row in rows:
        trace = logs[row["key"]]
        assert int(row["completed"]) == sum(t["state"] == "COMPLETED" for t in trace["tasks"])
        for src, dst in (
            ("overlaps", "conflict_task_ticks"),
            ("terminal_overlaps", "terminal_task_ticks"),
        ):
            assert len({(tick, t) for tick, t, _ in trace[src]}) == int(row[dst])
        if row["full_time"]:
            assert len(trace["tasks"]) == int(row["planned"]) == int(row["completed"])
            assert float(row["full_time"]) == max(t["completed_at"] for t in trace["tasks"])
    figures = {}
    groups = []
    for arm in ARMS:
        members = [r for r in rows if r["condition"] == arm]
        deltas = {}
        for method in ("quorum", "contract"):
            selected = [r for r in members if r["method"] == method]

            groups.append(
                dict(
                    condition=arm,
                    method=method,
                    runs=len(selected),
                    planned=total(selected, "planned"),
                    completed=total(selected, "completed"),
                    full=sum(bool(r["full_time"]) for r in selected),
                    conflicting_runs=sum(int(r["conflict_task_ticks"]) > 0 for r in selected),
                    conflict_task_ticks=total(selected, "conflict_task_ticks"),
                    terminal_task_ticks=total(selected, "terminal_task_ticks"),
                    sent=total(selected, "sent"),
                )
            )
        for col in ("full_time", "sent"):
            pairs = {}
            for r in members:
                pairs.setdefault((r["case"], r["seed"]), {})[r["method"]] = r[col]
            assert all(set(p) == {"quorum", "contract"} for p in pairs.values())
            deltas[col] = [
                float(p["quorum"]) - float(p["contract"]) for p in pairs.values() if all(p.values())
            ]
        figures[arm] = deltas
    with (HERE / "summary.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=groups[0])
        writer.writeheader()
        writer.writerows(groups)
    for col, name, color, axis in (
        ("full_time", "protocol-time", "#24558a", "Парна різниця часу повного завершення, с"),
        ("sent", "protocol-traffic", "#993f22", "Парна різниця числа надісланих копій"),
    ):
        arms = [arm for arm in ARMS if figures[arm][col]]
        fig, ax = plt.subplots(
            figsize=(6.75, 2.65 if col == "full_time" else 3.05), layout="constrained"
        )
        for y, arm in enumerate(arms):
            vals = figures[arm][col]
            # Deterministic offsets separate observations with similar values.
            offsets = [(i - (len(vals) - 1) / 2) * 0.034 for i in range(len(vals))]
            ax.scatter(
                vals,
                [y + d for d in offsets],
                facecolors="white",
                edgecolors=color,
                marker="o",
                s=28,
                label="Окрема пара" if y == 0 else None,
            )
            ax.scatter(
                median(vals),
                y,
                marker="D",
                s=43,
                color="black",
                label="Медіана різниць" if y == 0 else None,
            )
        ax.axvline(0, color="#555555", ls="--", lw=0.8)
        ax.set_yticks(range(len(arms)), [LABELS[ARMS.index(a)] for a in arms])
        ax.invert_yaxis()
        ax.set_xlabel(axis)
        ax.grid(axis="x", alpha=0.22)
        fig.legend(
            *ax.get_legend_handles_labels(), loc="outside upper center", ncols=2, frameon=False
        )
        save(fig, name)


if __name__ == "__main__":
    main()
