import json
import subprocess
import sys

import pytest

from robot_fleet.__main__ import main
from robot_fleet.communication.demo import network_demo
from robot_fleet.models import EventKind


@pytest.mark.asyncio
async def test_demo_default_ownership_disconnect_recovery_and_sync():
    result = await network_demo()
    assert result["outcome"] == "RECOVERED"
    phases = {phase["phase"]: phase for phase in result["phases"]}
    assert phases["award_accept"]["valid_owners"] == ["r2"]
    assert phases["owner_disconnected"]["valid_owners"] == []
    assert phases["lease_expired"]["valid_owners"] == []
    assert phases["recovery"]["valid_owners"] == ["r3"]
    assert phases["reconnect_sync"]["valid_owners"] == ["r3"]
    kinds = {event["kind"] for event in result["events"]}
    assert {
        EventKind.MESSAGE_SENT,
        EventKind.MESSAGE_DELIVERED,
        EventKind.ROBOT_DISCONNECTED,
        EventKind.OWNERSHIP_CHANGED,
        EventKind.PEER_STATE_CHANGED,
    } <= kinds


@pytest.mark.asyncio
async def test_fault_demo_is_deterministic_and_reports_unavailability_honestly():
    first = await network_demo(latency=0.5, packet_loss=0.2, seed=42)
    second = await network_demo(latency=0.5, packet_loss=0.2, seed=42)
    assert first == second
    assert first["outcome"] == "RECOVERED"
    assert any(e["kind"] == EventKind.MESSAGE_DROPPED for e in first["events"])
    blocked = await network_demo(packet_loss=1, seed=42)
    assert blocked["outcome"] == "NO_QUORUM"
    assert all(not phase["valid_owners"] for phase in blocked["phases"])


def test_network_demo_cli(capsys):
    assert main(["network-demo", "--latency", "0.1", "--seed", "7"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["outcome"] == "RECOVERED"
    assert result["config"]["random_seed"] == 7


@pytest.mark.parametrize(
    "flags",
    [
        ["--packet-loss", "1.1"],
        ["--latency", "-1"],
        ["--latency", "nan"],
        ["--latency", "11"],
        ["--seed", "-1"],
    ],
)
def test_invalid_demo_flags_exit_two(flags, capsys):
    with pytest.raises(SystemExit) as error:
        main(["network-demo", *flags])
    assert error.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_network_demo_installed_module_entry_point():
    result = subprocess.run(
        [sys.executable, "-m", "robot_fleet", "network-demo", "--seed", "42"],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["outcome"] == "RECOVERED"
