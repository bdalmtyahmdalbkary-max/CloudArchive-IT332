"""Cluster and monitoring API, plus the internal node-to-node endpoints.

Public routes report what the cluster actually observed; internal routes are the
transport for the Bully algorithm and the heartbeat supervisor. The split is the
security boundary: everything under ``/internal/`` is token-protected, private-
source-restricted and blocked outright by Nginx.
"""

import logging
import time

from flask import Blueprint, jsonify, request

from app.config import Config
from app.distributed import bully, leader_manager
from app.distributed.heartbeat import heartbeat_service
from app.distributed.node import node_state
from app.services.document_service import document_service
from app.services.s3_service import DocumentNotFound, StorageUnavailable
from app.utils.security import admin_only, internal_only

logger = logging.getLogger(__name__)

monitoring_bp = Blueprint("monitoring", __name__)


# --- public monitoring ---------------------------------------------------


@monitoring_bp.get("/api/health")
def health():
    """Liveness for Docker health checks. Never touches S3."""
    snapshot = node_state.snapshot()
    return jsonify(
        {
            "status": "ok",
            "node_id": snapshot["node_id"],
            "role": snapshot["role"],
            "leader_id": snapshot["leader_id"],
            "election_state": snapshot["election_state"],
        }
    )


@monitoring_bp.get("/api/ready")
def ready():
    """Readiness including a real S3 reachability probe."""
    storage = leader_manager.storage_view()
    healthy = bool(storage.get("connected"))
    return (
        jsonify(
            {
                "status": "ready" if healthy else "degraded",
                "node_id": node_state.node_id(),
                "storage": storage,
            }
        ),
        200 if healthy else 503,
    )


@monitoring_bp.get("/api/node/status")
def node_status():
    return jsonify(leader_manager.local_node_view())


@monitoring_bp.get("/api/cluster/status")
def cluster_status():
    return jsonify(leader_manager.cluster_view())


@monitoring_bp.get("/api/leader")
def leader():
    snapshot = node_state.snapshot()
    return jsonify(
        {
            "leader_id": snapshot["leader_id"],
            "leader_priority": snapshot["leader_priority"],
            "term": snapshot["term"],
            "is_local_node": snapshot["leader_id"] == snapshot["node_id"],
            "election_state": snapshot["election_state"],
            "node_id": snapshot["node_id"],
            "priority": snapshot["priority"],
        }
    )


@monitoring_bp.get("/api/monitoring")
def monitoring_snapshot():
    """Everything the monitoring page needs, in one round trip."""
    cluster = leader_manager.cluster_view()
    storage = leader_manager.storage_view()

    try:
        summary = document_service.summary()
    except StorageUnavailable as exc:
        logger.warning("Stats unavailable for monitoring page: %s", exc.detail)
        summary = {"total_documents": 0, "uploaded_today": 0, "total_bytes": 0, "categories": {}}

    return jsonify(
        {
            "success": True,
            "status": leader_manager.status_label(cluster, storage),
            "cluster": cluster,
            "storage": storage,
            "summary": summary,
            "activity": document_service.recent_activity(8),
            "watched_at": time.time(),
        }
    )


@monitoring_bp.post("/api/election/start")
@admin_only
def start_election():
    """Run a Bully election on demand.

    Automatic failover never depends on this endpoint, but it lets the operator
    demonstrate the algorithm without killing a container. It is an operator
    action: forcing a contest on a healthy cluster is exactly what an intruder
    would do to cause churn, so the operator token is required.
    """
    if not node_state.peer_urls():
        return (
            jsonify(
                {
                    "success": False,
                    "error": "no_peers",
                    "message": "Single-node mode; an election would be trivial.",
                }
            ),
            400,
        )

    result = bully.run_election("manual", wait_for_coordinator=Config.ELECTION_TIMEOUT + 1)
    converged = result["election_state"] == "stable"
    return (
        jsonify(
            {
                "success": converged,
                "status": "completed" if converged else "pending",
                "leader_id": result["leader_id"],
                "term": result["term"],
                "election_state": result["election_state"],
                "result": result,
            }
        ),
        200 if converged else 202,
    )


@monitoring_bp.get("/api/messages")
def messages():
    return jsonify({"messages": node_state.messages(int(request.args.get("limit", 20)))})


# --- internal frames -----------------------------------------------------


@monitoring_bp.post("/internal/heartbeat")
@internal_only
def internal_heartbeat():
    payload = request.get_json(silent=True) or {}
    try:
        term = int(payload.get("term", 0))
        priority = int(payload.get("priority", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "invalid_payload"}), 400
    return jsonify(
        bully.handle_heartbeat(
            term=term, leader_id=str(payload.get("leader_id", "")), priority=priority
        )
    )


@monitoring_bp.post("/internal/election")
@internal_only
def internal_election():
    payload = request.get_json(silent=True) or {}
    try:
        term = int(payload.get("term", 0))
        priority = int(payload.get("priority", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "invalid_payload"}), 400
    reply = bully.handle_election(
        candidate=str(payload.get("candidate", "unknown")),
        payload_priority=priority,
        term=term,
    )
    return jsonify(reply)


@monitoring_bp.post("/internal/coordinator")
@internal_only
def internal_coordinator():
    payload = request.get_json(silent=True) or {}
    try:
        term = int(payload.get("term", 0))
        priority = int(payload.get("priority", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "invalid_payload"}), 400
    return jsonify(
        bully.handle_coordinator(
            term=term,
            leader_id=str(payload.get("leader_id", "")),
            priority=priority,
        )
    )


@monitoring_bp.post("/internal/ok")
@internal_only
def internal_ok():
    payload = request.get_json(silent=True) or {}
    node_state.log_message("OK", str(payload.get("from", "peer")), node_state.node_id(), "acknowledged")
    return jsonify({"received": True, "at": time.time()})


# --- admin ---------------------------------------------------------------


@monitoring_bp.post("/api/admin/seed")
@admin_only
def seed_archive():
    """Populate an empty bucket with real sample documents for the demo.

    These are genuine S3 objects with real bytes, viewable and deletable like any
    upload. The endpoint never runs when the archive already has content, so it
    cannot duplicate or overwrite a user's data.
    """
    try:
        created = document_service.seed_if_empty(node_id=node_state.node_id())
    except StorageUnavailable as exc:
        logger.error("Seed failed: %s", exc.detail)
        return (
            jsonify(
                {
                    "success": False,
                    "error": "storage_unavailable",
                    "reason": exc.reason,
                    "message": "Cannot seed without storage access.",
                }
            ),
            503,
        )

    return jsonify(
        {
            "success": True,
            "created": created,
            "message": (
                f"Created {created} sample documents" if created else "Archive already has documents"
            ),
        }
    )


@monitoring_bp.get("/api/admin/check/<doc_id>")
@admin_only
def check_document(doc_id: str):
    """Independent existence proof used by the demonstration script.

    Re-reads the object from S3 and reports what the bucket says, so the claim
    "the file is really stored" rests on a second call rather than on the upload
    response the application itself produced.
    """
    try:
        record = document_service.get(doc_id)
        from app.services.s3_service import S3Service

        head = S3Service().head_document(record["object_key"])
    except DocumentNotFound:
        return (
            jsonify({"success": False, "error": "not_found", "message": "No such document."}),
            404,
        )
    except StorageUnavailable as exc:
        return (
            jsonify(
                {
                    "success": False,
                    "error": "storage_unavailable",
                    "reason": exc.reason,
                    "message": "Could not verify the object.",
                }
            ),
            503,
        )

    return jsonify(
        {
            "success": True,
            "document_id": doc_id,
            "bucket": record.get("bucket"),
            "object_key": record["object_key"],
            "size_bytes": head["size"],
            "metadata_size_bytes": record.get("size_bytes"),
            "etag": head["etag"],
            "encryption": head.get("encryption"),
            "size_matches": head["size"] == record.get("size_bytes"),
            "storage_location": f"s3://{record.get('bucket')}/{record['object_key']}",
        }
    )