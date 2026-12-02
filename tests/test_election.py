"""Bully election: escalation, term guards, stale-claim rejection, tie-breaks.

The network is stubbed at ``requests.post/get`` so the *real* algorithm code in
``app.distributed.bully`` runs, including message construction and state
mutation. Nothing here asserts on log strings alone.
"""

import pytest

from app.distributed import bully
from app.distributed.node import node_state

PEER = "http://node2:5000"


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"unexpected status {self.status_code}")


@pytest.fixture
def node1_peer2(two_node):
    """Cluster state: this node is node1/10, peer node2 is /20."""
    node_state.init(
        node_id="node1",
        priority=10,
        peers=[PEER],
        peer_priorities={PEER: 20},
    )
    return node_state


@pytest.fixture
def no_network(monkeypatch):
    """Default: every outbound call fails, i.e. the peer is dead."""
    import requests

    def refuse(*_args, **_kwargs):
        raise requests.ConnectionError("peer down")

    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(requests, "get", refuse)


def test_lower_priority_node_escalates_instead_of_claiming_leadership(
    node1_peer2, monkeypatch
):
    import requests

    captured = {}

    def ok_to_election(url, json=None, timeout=None, headers=None):
        captured["url"] = url
        captured["body"] = json
        captured["headers"] = headers
        return FakeResponse(200, {"type": "OK", "node_id": "node2", "priority": 20, "term": 1})

    monkeypatch.setattr(requests, "post", ok_to_election)

    result = bully.run_election("unit-test")

    assert captured["url"] == f"{PEER}/internal/election"
    assert captured["body"]["candidate"] == "node1"
    assert captured["body"]["priority"] == 10
    assert captured["headers"]["X-Internal-Token"]
    # A node that received OK must not crown itself.
    assert result["is_leader"] is False
    assert result["election_state"] == "waiting"
    assert result["term"] == 1


def test_highest_node_claims_leadership_and_announces_coordinator(
    node1_peer2, monkeypatch
):
    import requests

    calls = []

    def post(url, json=None, timeout=None, headers=None):
        calls.append((url, json))
        if url.endswith("/internal/election"):
            # Higher peer cannot take over (it is down in this scenario), so it
            # answers NO rather than OK and node1 must crown itself.
            return FakeResponse(200, {"type": "NO", "node_id": "node2", "priority": 20})
        return FakeResponse(200, {"accepted": True})

    monkeypatch.setattr(requests, "post", post)

    result = bully.run_election("highest-wins")

    assert result["is_leader"] is True
    assert result["leader_id"] == "node1"
    assert result["election_state"] == "stable"

    coordinator_calls = [
        (url, body) for url, body in calls if url.endswith("/internal/coordinator")
    ]
    assert len(coordinator_calls) == 1
    assert coordinator_calls[0][1]["leader_id"] == "node1"
    assert coordinator_calls[0][1]["priority"] == 10


def test_escalation_ignores_peers_with_equal_or_lower_priority(
    node1_peer2, monkeypatch
):
    """Only strictly higher priorities may be asked to take over."""
    import requests

    node_state.init(
        node_id="node1",
        priority=10,
        peers=["http://low:5000", "http://peer:5000"],
        peer_priorities={"http://low:5000": 5, "http://peer:5000": 20},
    )
    seen = []

    def record(url, json=None, **kwargs):
        seen.append(url)
        return FakeResponse(200, {"type": "OK"})

    monkeypatch.setattr(requests, "post", record)
    bully.run_election("selective")

    assert f"http://peer:5000/internal/election" in seen
    assert f"http://low:5000/internal/election" not in seen


def test_single_node_becomes_leader_without_any_network_call(monkeypatch):
    import requests

    def explode(*_args, **_kwargs):
        raise AssertionError("single-node election must not touch the network")

    monkeypatch.setattr(requests, "post", explode)
    monkeypatch.setattr(requests, "get", explode)

    node_state.init(node_id="solo", priority=10, peers=[], peer_priorities={})
    result = bully.run_election("solo")

    assert result["is_leader"] is True
    assert result["leader_id"] == "solo"


def test_live_leader_reasserts_instead_of_yielding_to_a_stale_election(node1_peer2):
    """Booting a node must not steal leadership from a healthy leader."""
    node_state.become_leader(term=3)

    reply = bully.handle_election(candidate="node2", payload_priority=20, term=3)

    assert reply["type"] == "OK"
    assert reply["coordinator"] is True
    assert reply["term"] == 3
    assert node_state.is_leader() is True


def test_leader_reasserts_even_against_a_higher_priority_stale_candidate(
    node1_peer2,
):
    node_state.become_leader(term=7)
    reply = bully.handle_election(candidate="node2", payload_priority=99, term=6)
    assert reply["coordinator"] is True
    assert node_state.leader_id() == "node1"


def test_higher_priority_node_answers_ok_and_escalates(node1_peer2, monkeypatch):
    started = {}
    monkeypatch.setattr(
        bully, "run_election", lambda *args, **kwargs: started.setdefault("args", args)
    )

    reply = bully.handle_election(candidate="node2", payload_priority=5, term=2)

    assert reply["type"] == "OK"
    assert reply["priority"] == 10


def test_escalating_node_adopts_the_challenger_term(node1_peer2, monkeypatch):
    """Otherwise its COORDINATOR reply is rejected as stale and nobody converges."""
    monkeypatch.setattr(bully, "run_election", lambda *args, **kwargs: {})

    bully.handle_election(candidate="node2", payload_priority=5, term=9)

    # The next election must start above the challenge it is answering.
    assert node_state.term() == 9
    assert node_state.next_term() == 10


def test_leader_raises_its_term_past_a_newer_challenge(node1_peer2, monkeypatch):
    announced = {}
    monkeypatch.setattr(
        bully,
        "announce_all",
        lambda term, leader_id, priority: announced.update(term=term) or 1,
    )
    node_state.become_leader(term=2)

    reply = bully.handle_election(candidate="node2", payload_priority=20, term=6)

    assert reply["coordinator"] is True
    assert reply["term"] == 7
    assert announced["term"] == 7


def test_lower_priority_candidate_receives_no(node1_peer2):
    node_state.init(
        node_id="node1",
        priority=10,
        peers=["http://node2:5000", "http://node3:5000"],
        peer_priorities={"http://node2:5000": 20, "http://node3:5000": 30},
    )
    # node1 is not the leader and the candidate outranks it.
    node_state.follow("node3", 1, 30)

    reply = bully.handle_election(candidate="node3", payload_priority=30, term=2)

    assert reply["type"] == "NO"
    assert node_state.leader_id() == "node3"


def test_equal_priority_is_broken_by_higher_node_id(node1_peer2):
    node_state.init(
        node_id="node2",
        priority=10,
        peers=["http://node1:5000"],
        peer_priorities={"http://node1:5000": 10},
    )
    reply = bully.handle_election(candidate="node1", payload_priority=10, term=1)
    assert reply["type"] == "OK"
    assert reply["node_id"] == "node2"


def test_coordinator_with_higher_term_is_accepted(node1_peer2):
    node_state.set_term(2)
    reply = bully.handle_coordinator(term=5, leader_id="node2", priority=20)

    assert reply["accepted"] is True
    assert node_state.leader_id() == "node2"
    assert node_state.term() == 5
    assert node_state.is_leader() is False


def test_coordinator_with_lower_term_is_rejected(node1_peer2):
    node_state.set_term(9)
    node_state.follow("node1", 9, 10)

    reply = bully.handle_coordinator(term=4, leader_id="node2", priority=20)

    assert reply["accepted"] is False
    assert reply["reason"] == "stale_term"
    assert node_state.term() == 9


def test_equal_term_conflict_is_won_by_the_stronger_pair(node1_peer2):
    """Split-brain mitigation: (priority, node_id) decides, deterministically."""
    node_state.become_leader(term=4)

    weaker = bully.handle_coordinator(term=4, leader_id="node0", priority=5)

    assert weaker["accepted"] is False
    assert weaker["reason"] == "weaker_claim"
    assert node_state.leader_id() == "node1"

    stronger = bully.handle_coordinator(term=4, leader_id="node2", priority=20)

    assert stronger["accepted"] is True
    assert node_state.leader_id() == "node2"


def test_accepting_ourselves_as_coordinator_confirms_leadership(node1_peer2):
    node_state.set_term(1)
    reply = bully.handle_coordinator(term=2, leader_id="node1", priority=10)

    assert reply["accepted"] is True
    assert node_state.is_leader() is True
    assert node_state.term() == 2


def test_escalation_does_not_overwrite_a_state_that_converged_meanwhile(
    node1_peer2, monkeypatch
):
    """The synchronous escalation can be overtaken by the winner's announcement."""
    import requests

    def post_with_concurrent_announcement(url, json=None, timeout=None, headers=None):
        # Simulate node2 announcing COORDINATOR while node1 waits for the OK.
        bully.handle_coordinator(term=(json or {}).get("term", 1) + 1, leader_id="node2", priority=20)
        return FakeResponse(200, {"type": "OK", "node_id": "node2", "priority": 20})

    monkeypatch.setattr(requests, "post", post_with_concurrent_announcement)

    result = bully.run_election("race")

    assert result["leader_id"] == "node2"
    assert result["election_state"] == "stable"


def test_heartbeat_from_leader_marks_liveness_and_adopts_leader(node1_peer2):
    node_state.set_term(1)
    reply = bully.handle_heartbeat(term=3, leader_id="node2", priority=20)

    assert reply["accepted"] is True
    assert node_state.leader_id() == "node2"
    assert node_state.heartbeat_age() < 1.0


def test_stale_heartbeat_is_rejected(node1_peer2):
    node_state.set_term(8)
    reply = bully.handle_heartbeat(term=2, leader_id="node2", priority=20)

    assert reply["accepted"] is False
    assert reply["reason"] == "stale_term"


def test_announce_counts_only_accepting_peers(node1_peer2, monkeypatch):
    import requests

    def post(url, json=None, **kwargs):
        if "node2" in url:
            return FakeResponse(200, {"accepted": True})
        return FakeResponse(200, {"accepted": False})

    node_state.init(
        node_id="node1",
        priority=10,
        peers=["http://node2:5000", "http://node3:5000"],
        peer_priorities={"http://node2:5000": 5, "http://node3:5000": 6},
    )
    monkeypatch.setattr(requests, "post", post)

    accepted = bully.announce_all(term=1, leader_id="node1", priority=10)

    assert accepted == 1


def test_unreachable_peer_is_marked_dead(node1_peer2, monkeypatch, no_network):
    bully.announce_all(term=1, leader_id="node1", priority=10)
    assert node_state.peers_snapshot()[PEER]["alive"] is False


def test_status_probe_returns_none_when_the_peer_is_down(node1_peer2, no_network):
    assert bully.fetch_status(PEER) is None


def test_status_probe_marks_the_peer_seen(node1_peer2, monkeypatch):
    import requests

    requested = {}

    def get(url, **kwargs):
        requested["url"] = url
        return FakeResponse(
            200, {"node_id": "node2", "priority": 20, "role": "leader", "term": 2}
        )

    monkeypatch.setattr(requests, "get", get)

    payload = bully.fetch_status(PEER)

    # Regression guard: the probe must target the route that actually exists.
    assert requested["url"] == f"{PEER}/api/node/status"
    assert payload["node_id"] == "node2"
    assert node_state.peers_snapshot()[PEER]["alive"] is True


def test_every_internal_and_probe_path_exists_in_the_url_map(two_node):
    """The Bully layer hard-codes peer URLs; each one must be a real route."""
    rules = {rule.rule for rule in two_node.url_map.iter_rules()}

    expected = {
        "/api/node/status",
        "/internal/heartbeat",
        "/internal/election",
        "/internal/coordinator",
    }
    assert expected <= rules