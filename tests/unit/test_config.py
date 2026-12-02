from dataclasses import FrozenInstanceError, asdict, replace

import pytest

from robot_fleet.models import (
    AuctionConfig,
    BidWeights,
    CommunicationConfig,
    EnergyConfig,
    SimulationConfig,
)


@pytest.mark.parametrize(
    "config,fields",
    [
        (SimulationConfig, {"tick_duration": 0}),
        (SimulationConfig, {"tick_duration": float("nan")}),
        (SimulationConfig, {"speed": -1}),
        (SimulationConfig, {"speed": True}),
        (SimulationConfig, {"robot_speed": float("inf")}),
        (SimulationConfig, {"default_service_duration": 0}),
        (SimulationConfig, {"seed": -1}),
        (SimulationConfig, {"seed": True}),
        (SimulationConfig, {"replan_after_ticks": 0}),
        (SimulationConfig, {"energy": {}}),
        (SimulationConfig, {"communication": None}),
        (SimulationConfig, {"auction": "invalid"}),
        (CommunicationConfig, {"latency": -1}),
        (CommunicationConfig, {"jitter": 0.1}),
        (CommunicationConfig, {"packet_loss": 1.1}),
        (CommunicationConfig, {"packet_loss": -0.1}),
        (CommunicationConfig, {"packet_loss": float("nan")}),
        (CommunicationConfig, {"radius": -1}),
        (CommunicationConfig, {"radius": float("inf")}),
        (CommunicationConfig, {"mailbox_capacity": 0}),
        (CommunicationConfig, {"mailbox_capacity": 1.5}),
        (EnergyConfig, {"movement_per_cell": -1}),
        (EnergyConfig, {"charging_per_second": 0}),
        (EnergyConfig, {"reserve_percent": 30}),
        (EnergyConfig, {"restore_percent": 20}),
        (EnergyConfig, {"low_battery_percent": 101}),
        (EnergyConfig, {"restore_percent": 101}),
        (AuctionConfig, {"lease_duration": 8}),
        (AuctionConfig, {"grant_timeout": 0}),
        (AuctionConfig, {"renewal_margin": 0}),
        (AuctionConfig, {"retry_delay": 0}),
        (AuctionConfig, {"weights": {}}),
        (BidWeights, {"distance": -1}),
        (BidWeights, {"energy": float("inf")}),
        (BidWeights, {"distance": 0, "energy": 0, "workload": 0}),
    ],
)
def test_configuration_validation(config, fields):
    with pytest.raises(ValueError):
        config(**fields)


def test_defaults_nested_immutability_and_serialization():
    config = SimulationConfig()
    assert config.tick_duration == 0.1
    assert config.communication.radius is None
    assert asdict(config)["auction"]["weights"]["workload"] == 1
    with pytest.raises(FrozenInstanceError):
        config.energy.reserve_percent = 10
    changed = replace(config, speed=10)
    assert changed.speed == 10
    assert config.speed == 1
    assert changed.tick_duration == config.tick_duration


@pytest.mark.parametrize("loss", [0, 1])
def test_packet_loss_boundaries(loss):
    assert CommunicationConfig(packet_loss=loss).packet_loss == loss


def test_radius_zero_and_jitter_boundary():
    assert CommunicationConfig(latency=0.5, jitter=0.5, radius=0).radius == 0
