from dataclasses import replace

import pytest

from robot_fleet.communication import Message, MessageType
from robot_fleet.communication.messages import AcceptPayload
from robot_fleet.models import AuctionConfig, BidWeights, SimulationConfig, Task
from robot_fleet.navigation.grid import GridMap
from robot_fleet.simulation.engine import SimulationEngine
from robot_fleet.task_allocation.cost import BidEstimate, choose_winner, estimate_bid
from robot_fleet.task_allocation.records import LeaseCertificate, LeaseProposal
from tests.integration.test_m3_engine import configuration, scenario


@pytest.mark.parametrize(
    "fields",
    [
        {"cost": -1},
        {"cost": float("nan")},
        {"energy": float("inf")},
        {"workload": True},
        {"distance": True},
        {"distance": 2},
        {"route": [(1, 0)]},
        {"route": ((True, 0),)},
    ],
)
def test_bid_estimate_is_validated_and_immutable(fields):
    with pytest.raises(ValueError):
        BidEstimate(
            **({"cost": 1, "distance": 1, "energy": 1, "workload": 0, "route": ((1, 0),)} | fields)
        )


def test_bid_route_rejects_jumps_and_empty_bidder():
    with pytest.raises(ValueError):
        BidEstimate(1, 2, 1, 0, ((1, 0), (3, 0)))
    with pytest.raises(ValueError):
        choose_winner({"": 0})


@pytest.mark.parametrize("value", [0, -1, True, float("nan"), float("inf")])
def test_aging_interval_is_positive_finite_configuration(value):
    with pytest.raises(ValueError):
        AuctionConfig(aging_interval=value)


def test_finite_weights_cannot_produce_infinite_wire_cost():
    config = SimulationConfig(auction=AuctionConfig(weights=BidWeights(1e308, 0, 0)))
    robot = scenario().robots[0]
    assert estimate_bid(GridMap(5, 3), robot, Task("t", (2, 0)), config) is None


@pytest.mark.asyncio
async def test_past_absolute_horizon_is_rejected():
    async with SimulationEngine(scenario()) as engine:
        await engine.step()
        await engine.step()
        with pytest.raises(ValueError, match="precede"):
            await engine.run_until_complete(max_sim_time=0.1)


@pytest.mark.asyncio
async def test_unsafe_liveness_budget_is_visible_without_weakening_quorum_safety():
    from robot_fleet.models import CommunicationConfig

    config = configuration(communication=CommunicationConfig(latency=2))
    async with SimulationEngine(scenario(config=config)) as engine:
        assert len(engine.timing_warnings) == 2
        result = await engine.run_until_complete(max_sim_time=2)
        assert result.metrics.total_distance == 0
        engine.assert_invariants()


@pytest.mark.asyncio
async def test_stale_renewal_anchor_cannot_shorten_a_newer_live_reservation(fleet):
    await fleet.establish()
    prior = fleet.nodes["r2"].ownership["t1"].certificate
    await fleet.advance(100)
    await fleet.nodes["r2"].renew("t1")
    await fleet.flush()
    voter = fleet.nodes["r1"]
    before = voter.reservations["t1"]
    shortening = LeaseProposal("t1", before.epoch + 2, "r2", "r2", 10, 13, 16)
    request = Message(
        "shorten",
        "r2",
        None,
        MessageType.TASK_ACCEPT,
        10,
        AcceptPayload(shortening, previous=prior),
        correlation_id="old-anchor",
    )
    await voter.handle(request)
    assert voter.reservations["t1"] == before
    assert voter.valid_owner("t1") == "r2"


@pytest.mark.asyncio
@pytest.mark.parametrize("voters", [("r2",), ("ghost", "r2")])
async def test_weak_or_unknown_previous_voters_do_not_authorize_renewal(fleet, voters):
    await fleet.establish()
    await fleet.advance(100)
    old = fleet.nodes["r2"].ownership["t1"].certificate
    prior = LeaseCertificate(old.proposal, voters)
    proposal = LeaseProposal("t1", 3, "r2", "r2", 10, 13, 25)
    before = fleet.nodes["r1"].reservations["t1"]
    await fleet.nodes["r1"].handle(
        Message(
            "weak",
            "r2",
            None,
            MessageType.TASK_ACCEPT,
            10,
            AcceptPayload(proposal, previous=prior),
            correlation_id="prior",
        )
    )
    assert fleet.nodes["r1"].reservations["t1"] == before


@pytest.mark.asyncio
async def test_only_waiting_descriptions_enter_sync_and_task_identity_cannot_change(fleet):
    await fleet.discover()
    node = fleet.nodes["r1"]
    with pytest.raises(ValueError):
        node.learn_task(Task("t1", (5, 5)).assign("r2", 0))
    with pytest.raises(ValueError):
        node.learn_task(replace(node.tasks["t1"], priority=2))
    description = Task("t1", (5, 5)).assign("r2", 0).requeue(0)
    node.learn_task(description)
    await node.synchronize()
    await fleet.flush()
    assert all(n.tasks["t1"] == description for n in fleet.nodes.values())
