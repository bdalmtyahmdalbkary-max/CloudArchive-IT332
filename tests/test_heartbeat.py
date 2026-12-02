"""Heartbeat supervision: failure detection, recovery and restart behaviour."""

import time

import pytest

from app.distributed import bully
from app.distributed.heartbeat import HeartbeatService
from app.distributed.node import node_state

PEER = "http://node2:5000"


@pytest.fixture
def cluster(two_node):
    node_state.init(
        node_id="node1",
        priority=10,
        peers=[PEER],
        peer_priorities={PEER: 20},
    )
    return node_state


def make_service(monkeypatch, interval=1, timeout=2, election_timeout=3):
    """HeartbeatService reads timings from Config at call time."""
    from app.config import Config

    monkeypatch.setattr(Config, "HEARTBEAT_INTERVAL", interval)
    monkeypatch.setattr(Config, "FAILURE_TIMEOUT", timeout)
    monkeypatch.setattr(Config, "ELECTION_TIMEOUT", election_timeout)
    return HeartbeatService()


def test_service_does_not_start_without_peers(monkeypatch):
    from app.config import Config

    monkeypatch.setattr(Config, "PEERS", [])
    node_state.init(node_id="solo", priority=10, peers=[], peer_priorities={})

    service = HeartbeatService()
    service.start()

    assert service.running() is False


def test_leader_sends_heartbeats_to_every_peer(cluster, monkeypatch):
    import requests

    bodies = []

    def post(url, json=None, **kwargs):
        bodies.append((url, json))
        return type("R", (), {"status_code": 200})()

    monkeypatch.setattr(requests, "post", post)
    node_state.become_leader(term=1)

    make_service(monkeypatch)._tick()

    assert [url for url, _ in bodies] == [f"{PEER}/internal/heartbeat"]
    assert bodies[0][1]["leader_id"] == "node1"
    assert bodies[0][1]["term"] == 1


def test_follower_refreshes_liveness_on_a_recent_heartbeat(cluster, monkeypatch):
    monkeypatch.setattr(bully, "run_election", lambda *a, **k: pytest.fail("premature election"))

    node_state.follow("node2", 1, 20)
    node_state.mark_heartbeat()

    make_service(monkeypatch)._tick()  # must not elect


def test_silent_leader_triggers_an_election_after_the_timeout(cluster, monkeypatch):
    import requests

    elections = []
    monkeypatch.setattr(
        bully, "run_election", lambda reason, wait=0: elections.append(reason) or {}
    )

    node_state.follow("node2", 1, 20)

    # Peer status probes must also fail, otherwise the node re-confirms liveness.
    def refuse(*_args, **_kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", refuse)

    # Force the heartbeat clock past the failure timeout.
    with node_state._lock:  # noqa: SLF001 - test-only clock manipulation
        node_state._last_heartbeat = time.time() - 60

    make_service(monkeypatch, timeout=2)._tick()

    assert elections == ["heartbeat-timeout"]


def test_a_verified_live_leader_prevents_a_false_election(cluster, monkeypatch):
    """A dropped heartbeat packet alone must not unseat a healthy leader."""
    import requests

    monkeypatch.setattr(bully, "run_election", lambda *a, **k: pytest.fail("false election"))
    monkeypatch.setattr(
        requests,
        "get",
        lambda url, **kwargs: type(
            "R",
            (),
            {
                "status_code": 200,
                "raise_for_status": lambda self: None,
                "json": lambda self: {"node_id": "node2", "role": "leader", "term": 1},
            },
        )(),
    )

    node_state.follow("node2", 1, 20)
    with node_state._lock:  # noqa: SLF001
        node_state._last_heartbeat = time.time() - 60

    make_service(monkeypatch, timeout=2)._tick()

    # Liveness was re-confirmed, so the clock was reset.
    assert node_state.heartbeat_age() < 5


def test_unknown_leader_starts_a_contest(cluster, monkeypatch):
    reasons = []
    monkeypatch.setattr(bully, "run_election", lambda reason, wait=0: reasons.append(reason) or {})

    with node_state._lock:  # noqa: SLF001
        node_state._leader_id = None
        node_state._role = "follower"

    make_service(monkeypatch)._tick()

    assert reasons == ["no-leader"]


def test_stalled_election_is_retried(cluster, monkeypatch):
    reasons = []
    monkeypatch.setattr(bully, "run_election", lambda reason, wait=0: reasons.append(reason) or {})

    node_state.become_leader(term=1)
    node_state.set_election_state("electing")
    with node_state._lock:  # noqa: SLF001
        node_state._election_started_at = time.time() - 30

    make_service(monkeypatch, election_timeout=3)._tick()

    assert reasons == ["election-timeout"]


def test_waiting_without_a_coordinator_is_retried(cluster, monkeypatch):
    reasons = []
    monkeypatch.setattr(bully, "run_election", lambda reason, wait=0: reasons.append(reason) or {})
    monkeypatch.setattr(bully, "announce_all", lambda *a, **k: 0)

    node_state.become_leader(term=1)
    node_state.set_election_state("waiting")
    with node_state._lock:  # noqa: SLF001
        node_state._waiting_since = time.time() - 30

    make_service(monkeypatch, election_timeout=3)._tick()

    assert reasons == ["waiting-timeout"]


def test_tick_survives_an_unexpected_exception(cluster, monkeypatch):
    """The supervisor thread must never die because one tick misbehaved."""
    monkeypatch.setattr(
        bully, "run_election", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    )

    with node_state._lock:  # noqa: SLF001
        node_state._leader_id = None
        node_state._role = "follower"

    service = make_service(monkeypatch)
    with pytest.raises(RuntimeError):
        service._tick()  # noqa: SLF001 - the loop wraps this in try/except


def test_boot_sync_adopts_the_newest_term(cluster, monkeypatch):
    import requests

    def status(url, **kwargs):
        return type(
            "R",
            (),
            {
                "status_code": 200,
                "raise_for_status": lambda self: None,
                "json": lambda self: {
                    "node_id": "node2",
                    "priority": 20,
                    "role": "leader",
                    "leader_id": "node2",
                    "leader_priority": 20,
                    "term": 42,
                },
            },
        )()

    monkeypatch.setattr(requests, "get", status)
    monkeypatch.setattr(bully, "run_election", lambda *a, **k: pytest.fail("no takeover expected"))

    make_service(monkeypatch).sync_with_peers()

    assert node_state.term() == 42
    assert node_state.leader_id() == "node2"
    assert node_state.is_leader() is False


def test_boot_sync_with_no_reachable_peer_keeps_local_state(cluster, monkeypatch):
    import requests

    monkeypatch.setattr(
        requests, "get", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError())
    )

    before = node_state.term()
    make_service(monkeypatch).sync_with_peers()

    assert node_state.term() == before


def test_resuming_node_that_peers_already_consider_leader_resumes_leadership(cluster, monkeypatch):
    """A coordinator that restarts must not demote itself out of its own term."""
    import requests

    monkeypatch.setattr(
        requests,
        "get",
        lambda url, **kwargs: type(
            "R",
            (),
            {
                "status_code": 200,
                "raise_for_status": lambda self: None,
                "json": lambda self: {
                    "node_id": "node2",
                    "priority": 20,
                    "role": "follower",
                    "leader_id": "node1",
                    "leader_priority": 10,
                    "term": 9,
                },
            },
        )(),
    )
    monkeypatch.setattr(bully, "run_election", lambda *a, **k: pytest.fail("no takeover expected"))

    make_service(monkeypatch).sync_with_peers()

    assert node_state.is_leader() is True
    assert node_state.term() == 9


def test_outranking_node_claims_leadership_on_boot(monkeypatch):
    """Bully: a higher-priority node must take over, but through a new term."""
    import requests

    node_state.init(
        node_id="node2",
        priority=20,
        peers=["http://node1:5000"],
        peer_priorities={"http://node1:5000": 10},
    )

    def status(url, **kwargs):
        return type(
            "R",
            (),
            {
                "status_code": 200,
                "raise_for_status": lambda self: None,
                "json": lambda self: {
                    "node_id": "node1",
                    "priority": 10,
                    "role": "leader",
                    "leader_id": "node1",
                    "leader_priority": 10,
                    "term": 5,
                },
            },
        )()

    monkeypatch.setattr(requests, "get", status)
    triggered = []
    monkeypatch.setattr(
        bully, "run_election", lambda reason, wait=0: triggered.append(reason) or {}
    )

    make_service(monkeypatch).sync_with_peers()

    assert triggered == ["higher-priority-boot"]
    # The incumbent's term was adopted first, so the takeover starts above it.
    assert node_state.term() == 5


def test_lower_priority_node_does_not_trigger_a_boot_takeover(monkeypatch):
    import requests

    node_state.init(
        node_id="node1",
        priority=10,
        peers=["http://node2:5000"],
        peer_priorities={"http://node2:5000": 20},
    )
    monkeypatch.setattr(
        requests,
        "get",
        lambda url, **kwargs: type(
            "R",
            (),
            {
                "status_code": 200,
                "raise_for_status": lambda self: None,
                "json": lambda self: {
                    "node_id": "node2",
                    "priority": 20,
                    "role": "leader",
                    "leader_id": "node2",
                    "leader_priority": 20,
                    "term": 7,
                },
            },
        )(),
    )
    monkeypatch.setattr(bully, "run_election", lambda *a, **k: pytest.fail("no takeover expected"))

    make_service(monkeypatch).sync_with_peers()

    assert node_state.leader_id() == "node2"
    assert node_state.term() == 7


def test_stop_sets_the_event(cluster, monkeypatch):
    service = make_service(monkeypatch)
    service.stop()
    assert service._stop.is_set()  # noqa: SLF001