"""The coordination log must survive the heartbeat noise it generates.

The leader emits one HEARTBEAT frame per peer per interval. With a one-second
interval that is ~60 frames a minute, so a naive fixed-size deque silently drops
the ELECTION, HEARTBEAT_TIMEOUT and COORDINATOR frames that explain a failover —
which is exactly what an operator looks for during the live demo. These tests
pin the eviction policy that keeps them.
"""

from app.distributed.node import (
    CRITICAL_KINDS,
    MESSAGE_BACKLOG,
    NodeState,
    node_state,
)


def fresh_state() -> NodeState:
    state = NodeState()
    state.init(node_id="node1", priority=10, peers=[], peer_priorities={})
    return state


def test_routine_heartbeats_never_evict_a_state_change():
    state = fresh_state()
    state.log_message("HEARTBEAT_TIMEOUT", "node2", "node1", "no heartbeat for 3.1s", 4)
    state.log_message("ELECTION", "node1", "*", "heartbeat-timeout", 5)
    state.log_message("COORDINATOR", "node1", "*", "announced to 1 peer(s)", 5)

    # A minute of leadership noise at a one-second interval.
    for index in range(MESSAGE_BACKLOG + 50):
        state.log_message("HEARTBEAT", "node1", "node2", "sent", 5)

    kinds = {frame["kind"] for frame in state.messages(MESSAGE_BACKLOG)}
    assert {"HEARTBEAT_TIMEOUT", "ELECTION", "COORDINATOR"} <= kinds
    assert len(state.messages(MESSAGE_BACKLOG + 100)) <= MESSAGE_BACKLOG


def test_the_log_stays_bounded_even_when_every_frame_is_critical():
    state = fresh_state()
    for index in range(MESSAGE_BACKLOG + 25):
        state.log_message("ELECTION", "node1", "*", f"round {index}", index)

    frames = state.messages(MESSAGE_BACKLOG + 100)
    assert len(frames) == MESSAGE_BACKLOG
    # Newest first, and the tail is what got dropped.
    assert frames[0]["detail"] == f"round {MESSAGE_BACKLOG + 24}"


def test_newest_frame_is_returned_first_and_limit_is_respected():
    state = fresh_state()
    state.log_message("BOOT", "node1", "*", "priority 10 online")
    state.log_message("COORDINATOR", "node1", "*", "announced", 1)

    frames = state.messages(1)
    assert len(frames) == 1
    assert frames[0]["kind"] == "COORDINATOR"


def test_critical_kinds_cover_the_failover_story():
    assert {
        "ELECTION",
        "COORDINATOR",
        "HEARTBEAT_TIMEOUT",
        "ELECTION_TIMEOUT",
        "LEADER_UNKNOWN",
        "REJECT",
    } <= set(CRITICAL_KINDS)
    assert "HEARTBEAT" not in CRITICAL_KINDS


def test_singleton_backlog_is_configured_for_a_two_node_demo():
    # The page requests 20; a two-node demo at a 2s interval produces 60/min.
    assert MESSAGE_BACKLOG >= 120
    assert node_state.messages(5) is not None