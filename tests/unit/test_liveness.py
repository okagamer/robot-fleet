from dataclasses import replace

import pytest

from robot_fleet.communication.liveness import HeartbeatConfig, PeerDirectory, PeerState, PeerView
from robot_fleet.communication.messages import Message, MessageType, StatusPayload
from robot_fleet.models import CommunicationStatus, RobotState


def status(at, *, state=RobotState.IDLE, sender="r2"):
    return Message(
        f"hb:{at}", sender, None, MessageType.HEARTBEAT, at, StatusPayload((1, 2), state)
    )


def test_peer_online_suspected_offline_recovery():
    peers = PeerDirectory("r1", ("r1", "r2"))
    assert peers.observe(status(0), 0)
    peer = peers.views[0]
    assert peer.liveness == PeerState.ONLINE
    assert peer.last_seen == 0
    assert peer.last_known_position == (1, 2)
    assert peer.last_known_state == RobotState.IDLE
    assert peers.refresh(2.9)[0].liveness == PeerState.ONLINE
    assert peers.refresh(3)[0].liveness == PeerState.SUSPECTED
    assert peers.refresh(6)[0].liveness == PeerState.OFFLINE
    assert peers.observe(status(7), 7)
    assert peers.views[0].liveness == PeerState.ONLINE
    assert peers.views[0].communication_status == CommunicationStatus.CONNECTED


def test_old_duplicate_and_delayed_heartbeats_do_not_refresh_age():
    peers = PeerDirectory("r1", ("r1", "r2"))
    assert peers.observe(status(2), 2)
    assert not peers.observe(status(1), 4)
    assert not peers.observe(status(2), 4)
    assert peers.views[0].last_seen == 2
    assert peers.refresh(8)[0].liveness == PeerState.OFFLINE
    assert peers.observe(status(3), 9)
    assert peers.views[0].liveness == PeerState.OFFLINE
    assert not peers.observe(status(10), 9)
    assert not peers.observe(status(9, sender="unknown"), 9)


@pytest.mark.parametrize("state", [RobotState.FAILED, RobotState.OFFLINE])
def test_explicit_status_and_recovery(state):
    peers = PeerDirectory("r1", ("r1", "r2"))
    peers.observe(status(0, state=state), 0)
    assert peers.views[0].liveness == PeerState.OFFLINE
    peers.observe(status(1), 1)
    assert peers.views[0].liveness == PeerState.ONLINE


def test_unseen_peer_and_disconnected_status():
    peers = PeerDirectory("r1", ("r1", "r2"), created_at=2)
    assert peers.refresh(7)[0].liveness == PeerState.SUSPECTED
    assert peers.refresh(8)[0].liveness == PeerState.OFFLINE
    message = status(9)
    message = replace(
        message,
        payload=replace(message.payload, communication_status=CommunicationStatus.DISCONNECTED),
    )
    peers.observe(message, 9)
    assert peers.views[0].liveness == PeerState.OFFLINE
    assert peers.views[0].last_known_state == RobotState.IDLE
    with pytest.raises(ValueError):
        peers.refresh(1)


@pytest.mark.parametrize(
    "fields",
    [
        {"peer_id": ""},
        {"last_seen": -1},
        {"last_known_position": [1, 2]},
        {"last_known_state": "IDLE"},
        {"liveness": "ONLINE"},
        {"communication_status": "CONNECTED"},
    ],
)
def test_invalid_peer_views(fields):
    with pytest.raises(ValueError):
        PeerView(**({"peer_id": "r2"} | fields))


def test_liveness_is_local_not_an_ownership_oracle():
    a = PeerDirectory("r1", ("r1", "r2"))
    b = PeerDirectory("r1", ("r1", "r2"), HeartbeatConfig(1, 4, 8))
    a.observe(status(0), 0)
    assert a.refresh(0)[0].liveness == PeerState.ONLINE
    assert b.refresh(0)[0].liveness == PeerState.SUSPECTED
    assert a.refresh(6)[0].liveness == PeerState.OFFLINE
    assert b.refresh(6)[0].liveness == PeerState.SUSPECTED
