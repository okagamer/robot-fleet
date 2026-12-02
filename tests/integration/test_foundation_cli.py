import json
import subprocess
import sys
from pathlib import Path

import pytest

from robot_fleet.__main__ import main
from robot_fleet.simulation import load_scenario, save_scenario

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "examples/scenarios/demo.json"


def test_validation_cli(capsys):
    assert main(["validate", str(DEMO)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["robots"] == 3
    assert output["tasks"] == 3
    assert output["width"] == 12


def test_planning_cli(capsys):
    assert main(["plan", str(DEMO), "--robot", "r1", "--task", "t1"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["distance"] == 13
    assert output["path"][0] == [1, 1]
    assert output["path"][-1] == [10, 1]


@pytest.mark.parametrize(
    "arguments",
    [
        ["validate", "no-such-scenario.json"],
        ["plan", str(DEMO), "--robot", "unknown", "--task", "t1"],
    ],
)
def test_invalid_cli_inputs_exit_two(arguments, capsys):
    with pytest.raises(SystemExit) as error:
        main(arguments)
    assert error.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_unreachable_cli_exit_one(tmp_path, capsys):
    document = load_scenario(DEMO).to_dict()
    document["grid"]["obstacles"] = [[5, y] for y in range(8)]
    from robot_fleet.simulation import Scenario

    path = tmp_path / "blocked.json"
    save_scenario(Scenario.from_dict(document), path)
    assert main(["plan", str(path), "--robot", "r1", "--task", "t1"]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["path"] is None and output["distance"] is None


def test_installed_headless_imports_in_fresh_process():
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import robot_fleet.models; "
            "import robot_fleet.navigation; import robot_fleet.simulation; "
            "import robot_fleet.agents; "
            "assert not any(m.startswith(('PySide6', 'matplotlib', 'pandas')) "
            "for m in sys.modules)",
        ],
        cwd=ROOT.parent,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr


def test_module_entry_point():
    process = subprocess.run(
        [sys.executable, "-m", "robot_fleet", "validate", str(DEMO)],
        cwd=ROOT.parent,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout)["robots"] == 3
