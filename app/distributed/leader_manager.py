"""Leader manager: the single place that composes a cluster-wide view.

The monitoring page and the dashboard both need the same facts — who leads, what
each node last reported, whether storage is reachable — and those facts come from
three sources: this process's own state, a live ``/node/status`` probe of each
peer, and an S3 reachability check. Composing them here keeps the routes thin and
guarantees both pages show identical numbers.
"""

import logging

from app.config import Config
from app.distributed import bully
from app.distributed.heartbeat import heartbeat_service
from app.distributed.node import node_state
from app.services.s3_service import S3Service, StorageUnavailable

logger = logging.getLogger(__name__)


def local_node_view() -> dict:
    """This node's own status, in the shape the API documents."""
    snapshot = node_state.snapshot()
    return {
        "node_id": snapshot["node_id"],
        "priority": snapshot["priority"],
        "role": snapshot["role"],
        "leader_id": snapshot["leader_id"],
        "term": snapshot["term"],
        "election_state": snapshot["election_state"],
        "heartbeat_age_seconds": snapshot["heartbeat_age_seconds"],
        "is_leader": snapshot["is_leader"],
        "peers": snapshot["peers"],
        "counters": snapshot["counters"],
    }


def cluster_view() -> dict:
    """Full cluster picture: local state, every peer probed live, and storage health.

    Peers are probed rather than trusted from the local cache, because the cache
    only knows what it was last told. The ``reachable`` flag is the difference
    between "we think node 2 is up" and "node 2 answered just now".
    """
    snapshot = node_state.snapshot()

    nodes = [
        {
            "node_id": snapshot["node_id"],
            "priority": snapshot["priority"],
            "role": snapshot["role"],
            "leader_id": snapshot["leader_id"],
            "term": snapshot["term"],
            "heartbeat_age_seconds": snapshot["heartbeat_age_seconds"],
            "election_state": snapshot["election_state"],
            "is_local": True,
            "reachable": True,
            "counters": snapshot["counters"],
        }
    ]

    for peer in sorted(snapshot["peers"], key=lambda url: snapshot["peers"][url].get("priority") or 0, reverse=True):
        payload = bully.fetch_status(peer)
        info = snapshot["peers"][peer]
        if payload:
            nodes.append(
                {
                    "node_id": payload.get("node_id", peer),
                    "url": peer,
                    "priority": payload.get("priority", info.get("priority")),
                    "role": payload.get("role"),
                    "leader_id": payload.get("leader_id"),
                    "term": payload.get("term"),
                    "heartbeat_age_seconds": payload.get("heartbeat_age_seconds"),
                    "election_state": payload.get("election_state"),
                    "is_local": False,
                    "reachable": True,
                    "counters": payload.get("counters", {}),
                }
            )
        else:
            nodes.append(
                {
                    "node_id": peer,
                    "url": peer,
                    "priority": info.get("priority"),
                    "role": "unreachable",
                    "leader_id": None,
                    "term": None,
                    "heartbeat_age_seconds": None,
                    "election_state": None,
                    "is_local": False,
                    "reachable": False,
                    "counters": {},
                }
            )

    reachable = sum(1 for node in nodes if node["reachable"])
    total = len(nodes)
    leader = snapshot["leader_id"]
    leader_node = next((node for node in nodes if node["node_id"] == leader), None)

    return {
        "observer": snapshot["node_id"],
        "leader_id": leader,
        "leader_priority": snapshot["leader_priority"],
        "leader_reachable": bool(leader_node and leader_node["reachable"]),
        "term": snapshot["term"],
        "election_state": snapshot["election_state"],
        "heartbeat_interval_seconds": Config.HEARTBEAT_INTERVAL,
        "failure_timeout_seconds": Config.FAILURE_TIMEOUT,
        "election_timeout_seconds": Config.ELECTION_TIMEOUT,
        "active_nodes": reachable,
        "total_nodes": total,
        "availability_percent": round((reachable / total) * 100, 1) if total else 100.0,
        "watchdog_running": heartbeat_service.running(),
        "nodes": nodes,
        "messages": snapshot["messages"] if "messages" in snapshot else node_state.messages(20),
        "counters": snapshot["counters"],
    }


def storage_view() -> dict:
    """S3 reachability, reported as data instead of raising into a page render."""
    try:
        return S3Service().health()
    except StorageUnavailable as exc:
        logger.warning("Storage health probe failed: %s", exc.detail)
        return {
            "connected": False,
            "bucket": Config.S3_BUCKET,
            "reason": exc.reason,
            "credential_source": "unknown",
        }


def status_label(cluster: dict, storage: dict) -> str:
    """One honest word for the dashboard, derived from the two probes."""
    if not storage.get("connected"):
        return "degraded"
    if cluster["active_nodes"] < cluster["total_nodes"]:
        return "partial"
    return "healthy"


__all__ = ["local_node_view", "cluster_view", "storage_view", "status_label"]