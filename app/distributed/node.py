"""Node identity and cluster membership state.

Every fact the distributed layer needs about this node and its peers lives here,
guarded by one re-entrant lock. Nothing else in the application keeps a copy, so
there is exactly one answer to "who is the leader" inside a process.

Peers are keyed by the exact string given in ``PEERS`` (a base URL), and each
entry carries the priority from ``PEER_PRIORITIES``. If a priority is missing,
the Bully comparison would read ``0`` and every node would elect itself — the
single most damaging defect this project can have, which is why
``Config.validate()`` refuses to boot without it.
"""

import threading
import time
from collections import deque

# How many coordination frames are retained for the monitoring page.
MESSAGE_BACKLOG = 200
# Frames that describe a state change. They are never the first thing evicted.
CRITICAL_KINDS = frozenset(
    {
        "ELECTION",
        "COORDINATOR",
        "HEARTBEAT_TIMEOUT",
        "ELECTION_TIMEOUT",
        "LEADER_UNKNOWN",
        "BOOT",
        "BOOT_SYNC",
        "BOOT_TAKEOVER",
        "REJECT",
    }
)


class NodeState:
    ROLE_LEADER = "leader"
    ROLE_FOLLOWER = "follower"
    ROLE_CANDIDATE = "candidate"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._node_id = "1"
        self._priority = 0
        self._peers: dict[str, dict] = {}
        self._role = self.ROLE_FOLLOWER
        self._leader_id: str | None = None
        self._leader_priority = 0
        self._term = 0
        self._election_state = "stable"  # stable | electing | waiting
        self._started_at = time.time()
        self._last_heartbeat = 0.0
        self._election_started_at = 0.0
        self._waiting_since = 0.0
        # Bounded coordination log. The cap is generous because the leader emits
        # one HEARTBEAT frame per peer per interval: at one second that is 60
        # frames a minute, which silently evicted the ELECTION and
        # HEARTBEAT_TIMEOUT frames an operator actually needs during a demo.
        # See ``log_message`` for the eviction policy that keeps those.
        self._messages: deque[dict] = deque(maxlen=MESSAGE_BACKLOG)
        self._request_count = 0
        self._upload_count = 0

    # --- lifecycle --------------------------------------------------------

    def init(self, node_id: str, priority: int, peers: list[str], peer_priorities: dict[str, int]) -> None:
        with self._lock:
            self._node_id = str(node_id)
            self._priority = int(priority)
            self._peers = {
                peer: {
                    "priority": peer_priorities.get(peer),
                    "alive": True,
                    "last_seen": 0.0,
                }
                for peer in peers
            }
            self._role = self.ROLE_LEADER if not peers else self.ROLE_FOLLOWER
            self._leader_id = self._node_id if not peers else None
            self._leader_priority = self._priority if not peers else 0
            self._term = 0
            self._election_state = "stable"
            self._last_heartbeat = time.time()

    # --- identity ---------------------------------------------------------

    def node_id(self) -> str:
        with self._lock:
            return self._node_id

    def priority(self) -> int:
        with self._lock:
            return self._priority

    def peer_urls(self) -> list[str]:
        with self._lock:
            return list(self._peers)

    def peer_priority(self, peer: str) -> int | None:
        with self._lock:
            return self._peers.get(peer, {}).get("priority")

    # --- leadership -------------------------------------------------------

    def term(self) -> int:
        with self._lock:
            return self._term

    def next_term(self) -> int:
        with self._lock:
            self._term += 1
            return self._term

    def set_term(self, term: int) -> None:
        with self._lock:
            self._term = max(self._term, int(term))

    def leader_id(self) -> str | None:
        with self._lock:
            return self._leader_id

    def is_leader(self) -> bool:
        with self._lock:
            return self._role == self.ROLE_LEADER and self._leader_id == self._node_id

    def become_leader(self, term: int) -> None:
        with self._lock:
            self._role = self.ROLE_LEADER
            self._leader_id = self._node_id
            self._leader_priority = self._priority
            self._term = max(self._term, int(term))
            self._election_state = "stable"
            self._last_heartbeat = time.time()

    def follow(self, leader_id: str, term: int, leader_priority: int = 0) -> None:
        with self._lock:
            if leader_id == self._node_id:
                # Guard against a stale announcement trying to demote ourselves
                # into following ourselves; treat it as confirmation of leadership.
                self._role = self.ROLE_LEADER
            else:
                self._role = self.ROLE_FOLLOWER
            self._leader_id = leader_id
            self._leader_priority = int(leader_priority)
            self._term = max(self._term, int(term))
            self._election_state = "stable"

    def leader_priority(self) -> int:
        with self._lock:
            return self._leader_priority

    def election_state(self) -> str:
        with self._lock:
            return self._election_state

    def set_election_state(self, state: str) -> None:
        with self._lock:
            now = time.time()
            if state == "electing" and self._election_state != "electing":
                self._election_started_at = now
            if state == "waiting" and self._election_state != "waiting":
                self._waiting_since = now
            self._election_state = state

    def election_age(self) -> float:
        with self._lock:
            if not self._election_started_at:
                return 0.0
            return time.time() - self._election_started_at

    def waiting_age(self) -> float:
        with self._lock:
            if not self._waiting_since:
                return 0.0
            return time.time() - self._waiting_since

    # --- liveness ---------------------------------------------------------

    def mark_heartbeat(self) -> None:
        with self._lock:
            self._last_heartbeat = time.time()

    def heartbeat_age(self) -> float:
        with self._lock:
            if not self._last_heartbeat:
                return 0.0
            return time.time() - self._last_heartbeat

    def mark_peer_seen(self, peer: str, priority: int | None = None) -> None:
        with self._lock:
            entry = self._peers.setdefault(
                peer, {"priority": None, "alive": True, "last_seen": 0.0}
            )
            entry["alive"] = True
            entry["last_seen"] = time.time()
            # A peer can report its own priority; adopt it only if we had none,
            # so a compromised or misconfigured peer cannot rewrite our config.
            if priority is not None and entry.get("priority") is None:
                entry["priority"] = int(priority)

    def mark_peer_dead(self, peer: str) -> None:
        with self._lock:
            if peer in self._peers:
                self._peers[peer]["alive"] = False

    def alive_peers(self) -> list[str]:
        with self._lock:
            return [peer for peer, info in self._peers.items() if info.get("alive", True)]

    def peers_snapshot(self) -> dict:
        with self._lock:
            return {peer: dict(info) for peer, info in self._peers.items()}

    # --- observability ----------------------------------------------------

    def log_message(
        self,
        kind: str,
        sender: str,
        recipient: str,
        detail: str = "",
        term: int | None = None,
    ) -> None:
        """Record one coordination frame.

        Periodic HEARTBEAT traffic is the background noise of this system: the
        leader emits one frame per peer per interval whether or not anything
        happens. When the backlog is full, a routine heartbeat is therefore
        evicted before any state change, so the frames that explain an outage
        survive the minute of noise that follows it.
        """
        with self._lock:
            if len(self._messages) >= MESSAGE_BACKLOG:
                self._evict_one()

            self._messages.appendleft(
                {
                    "kind": kind,
                    "sender": sender,
                    "recipient": recipient,
                    "detail": detail,
                    "term": self._term if term is None else term,
                    "at": time.time(),
                }
            )

    def _evict_one(self) -> None:
        """Drop the oldest routine frame; only evict a critical frame if forced.

        Called with the lock held. ``deque`` iterates oldest-first, so the first
        routine match is the least surprising thing to lose.
        """
        for frame in self._messages:
            if frame.get("kind") not in CRITICAL_KINDS:
                self._messages.remove(frame)
                return
        self._messages.pop()

    def messages(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return list(self._messages)[:limit]

    def count_request(self) -> None:
        """Count one handled API request (called from ``before_request``)."""
        with self._lock:
            self._request_count += 1

    def count_upload(self) -> None:
        """Count one successful upload.

        Only the upload counter moves here: the request itself has already been
        counted by ``before_request``, and incrementing both made the monitoring
        page report two requests per upload.
        """
        with self._lock:
            self._upload_count += 1

    def counters(self) -> dict:
        with self._lock:
            return {
                "requests_handled": self._request_count,
                "uploads_handled": self._upload_count,
                "uptime_seconds": int(time.time() - self._started_at),
            }

    # --- snapshot ---------------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "node_id": self._node_id,
                "priority": self._priority,
                "role": self._role,
                "leader_id": self._leader_id,
                "leader_priority": self._leader_priority,
                "term": self._term,
                "election_state": self._election_state,
                "heartbeat_age_seconds": round(
                    (time.time() - self._last_heartbeat) if self._last_heartbeat else 0.0, 3
                ),
                "election_age_seconds": round(
                    (time.time() - self._election_started_at) if self._election_started_at else 0.0, 3
                ),
                "peers": {peer: dict(info) for peer, info in self._peers.items()},
                "is_leader": self._role == self.ROLE_LEADER and self._leader_id == self._node_id,
                "counters": {
                    "requests_handled": self._request_count,
                    "uploads_handled": self._upload_count,
                    "uptime_seconds": int(time.time() - self._started_at),
                },
            }


node_state = NodeState()

__all__ = ["NodeState", "node_state"]