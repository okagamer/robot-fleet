"""Run three scenarios and export analytics reports with generation metadata."""

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget

from robot_fleet.analytics.evidence import prepare
from robot_fleet.analytics.ollama import OPTIONS, PREFERRED_MODELS
from robot_fleet.analytics.report import Report
from robot_fleet.gui.analytics_dialog import AnalyticsDialog
from robot_fleet.gui.report_pdf import save_pdf
from robot_fleet.simulation.engine import SimulationEngine
from robot_fleet.simulation.scenarios import load_scenario

SCENARIOS = {
    "normal": "m5_gui_demo.json",
    "failure": "m3_failure_demo.json",
    "charging": "m4_charging_demo.json",
}


async def observe(filename):
    scenario = load_scenario(Path("examples/scenarios") / filename)
    async with SimulationEngine(scenario) as engine:
        result = await engine.run_until_complete(max_sim_time=180)
        return prepare(
            scenario.name, engine.snapshot(), result.status, result.metrics, engine.events
        ), scenario.config.seed


def demo(app, evidence, preferred):
    owner = QWidget()
    dialog = AnalyticsDialog(evidence, owner)
    started = perf_counter()
    generated = False
    archive = {}
    poll = QTimer()

    def check():
        nonlocal generated
        if not dialog.probe_button.isEnabled():
            return
        if not generated:
            selected = dialog.models.findText(preferred)
            if selected >= 0:
                generated = True
                dialog.models.setCurrentIndex(selected)
                dialog.start()
                return
        report = dialog.report
        if not generated and dialog.models.count():
            report = Report(evidence, notice=f"Модель {preferred} відсутня серед локальних.")
        archive.update(
            report=report,
            probe_and_generation_seconds=perf_counter() - started,
            ollama_version=dialog.runtime or None,
            installed_models=[dialog.models.itemText(i) for i in range(dialog.models.count())],
            generation_requested=generated,
        )
        poll.stop()
        dialog.close()
        app.quit()

    poll.timeout.connect(check)
    poll.start(20)
    app.exec()
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default=PREFERRED_MODELS[0])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    for key, filename in SCENARIOS.items():
        start = perf_counter()
        evidence, seed = asyncio.run(observe(filename))
        simulation_seconds = perf_counter() - start
        result = demo(app, evidence, args.model)
        report = result.pop("report")
        metadata = {
            "scenario_file": filename,
            "scenario": evidence.scenario,
            "seed": seed,
            "status": evidence.status,
            "simulation_wall_seconds": simulation_seconds,
            "facts": evidence.values(),
            "requested_model": args.model,
            "requested_options": OPTIONS,
            "disable_thinking_if_supported": True,
            "report_mode": "ollama" if report.generation else "statistics",
            "generation": asdict(report.generation) if report.generation else None,
            "notice": report.notice,
            **result,
        }
        (args.output / f"{key}.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (args.output / f"{key}.md").write_text(report.markdown(), encoding="utf-8")
        (args.output / f"{key}.html").write_text(report.html(), encoding="utf-8")
        pdf_path = args.output / f"{key}.pdf"
        if not save_pdf(report, str(pdf_path)):
            raise OSError(f"Не вдалося зберегти звіт PDF у {pdf_path}")
        print(key, evidence.status, metadata["report_mode"], report.notice, flush=True)


if __name__ == "__main__":
    main()
