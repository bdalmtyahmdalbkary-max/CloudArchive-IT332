"""Document API: list, search, detail, access links, delete.

Reads always come from S3 metadata, so a document uploaded through one node is
visible through the other — the two containers are replicas of the service, not
two separate archives.
"""

import logging

from flask import Blueprint, jsonify, request

from app.distributed.node import node_state
from app.services.document_service import document_service
from app.services.s3_service import DocumentNotFound, REASON_ACCESS_DENIED, StorageUnavailable
from app.utils.validators import ValidationError

logger = logging.getLogger(__name__)

documents_bp = Blueprint("documents", __name__)


def _not_found(doc_id: str):
    return (
        jsonify(
            {
                "success": False,
                "error": "document_not_found",
                "message": f"No document with id '{doc_id}'.",
            }
        ),
        404,
    )


def _storage_failure(exc: StorageUnavailable, action: str):
    logger.error("%s failed (reason=%s): %s", action, exc.reason, exc.detail)
    status = 403 if exc.reason == REASON_ACCESS_DENIED else 503
    return (
        jsonify(
            {
                "success": False,
                "error": "storage_unavailable" if status == 503 else "storage_forbidden",
                "reason": exc.reason,
                "message": "Object storage is not available for this operation.",
            }
        ),
        status,
    )


@documents_bp.get("/api/documents")
def list_documents():
    """List documents with optional search, category and date filters."""
    try:
        records = document_service.list(
            search=request.args.get("q", ""),
            category=request.args.get("category", ""),
            date_from=request.args.get("from", ""),
            date_to=request.args.get("to", ""),
        )
    except StorageUnavailable as exc:
        return _storage_failure(exc, "List documents")
    except (ValueError, OSError) as exc:
        logger.error("Invalid filter: %s", exc)
        return (
            jsonify({"success": False, "error": "invalid_filter", "message": "Invalid filter value."}),
            400,
        )

    return jsonify(
        {
            "success": True,
            "count": len(records),
            "documents": [
                {
                    "id": record["id"],
                    "name": record.get("name"),
                    "filename": record.get("filename"),
                    "description": record.get("description"),
                    "category": record.get("category"),
                    "extension": record.get("extension"),
                    "size_bytes": record.get("size_bytes"),
                    "uploaded_at": record.get("uploaded_at"),
                    "storage": record.get("storage"),
                }
                for record in records
            ],
            "filters": {
                "search": request.args.get("q", ""),
                "category": request.args.get("category", ""),
                "from": request.args.get("from", ""),
                "to": request.args.get("to", ""),
            },
        }
    )


@documents_bp.get("/api/documents/<doc_id>")
def document_detail(doc_id: str):
    try:
        record = document_service.get(doc_id)
    except ValidationError as exc:
        return (
            jsonify({"success": False, "error": "invalid_id", "message": exc.message}),
            exc.status_code,
        )
    except DocumentNotFound:
        return _not_found(doc_id)
    except StorageUnavailable as exc:
        return _storage_failure(exc, "Document detail")

    link = document_service.access_url(doc_id, disposition="inline")
    download = document_service.access_url(doc_id, disposition="attachment")

    return jsonify(
        {
            "success": True,
            "document": {
                **record,
                "storage_location": f"s3://{record.get('bucket')}/{record.get('object_key')}",
                "url": link["url"],
                "url_available": link["available"],
                "download_url": download["url"],
                "download_url_available": download["available"],
            },
        }
    )


@documents_bp.get("/api/documents/<doc_id>/link")
def document_link(doc_id: str):
    """Mint a fresh presigned URL. Nothing is cached, so links always expire."""
    disposition = request.args.get("disposition", "inline")
    if disposition not in {"inline", "attachment"}:
        return (
            jsonify(
                {"success": False, "error": "invalid_disposition", "message": "Use inline or attachment."}
            ),
            400,
        )
    try:
        result = document_service.access_url(doc_id, disposition=disposition)
    except ValidationError as exc:
        return (
            jsonify({"success": False, "error": "invalid_id", "message": exc.message}),
            exc.status_code,
        )
    except DocumentNotFound:
        return _not_found(doc_id)
    except StorageUnavailable as exc:
        return _storage_failure(exc, "Presign")

    if not result["available"]:
        return (
            jsonify(
                {
                    "success": False,
                    "error": "link_unavailable",
                    "reason": result["reason"],
                    "message": "The document exists but its link could not be generated.",
                }
            ),
            503,
        )
    return jsonify(
        {
            "success": True,
            "id": doc_id,
            "url": result["url"],
            "expires_in_seconds": 900,
            "disposition": disposition,
        }
    )


@documents_bp.delete("/api/documents/<doc_id>")
def delete_document(doc_id: str):
    try:
        result = document_service.delete(doc_id, node_id=node_state.node_id())
    except ValidationError as exc:
        return (
            jsonify({"success": False, "error": "invalid_id", "message": exc.message}),
            exc.status_code,
        )
    except DocumentNotFound:
        return _not_found(doc_id)
    except StorageUnavailable as exc:
        return _storage_failure(exc, "Delete")

    body = {
        "success": True,
        "message": "Document deleted",
        "id": result["id"],
        "object_removed": result["object_removed"],
    }
    if not result["object_removed"]:
        body["warning"] = "Metadata removed; the stored object will be cleaned up by lifecycle policy."
    return jsonify(body)


@documents_bp.get("/api/stats")
def stats():
    """Dashboard aggregates, computed from the real archive."""
    try:
        summary = document_service.summary()
    except StorageUnavailable as exc:
        return _storage_failure(exc, "Stats")

    return jsonify(
        {
            "success": True,
            "summary": summary,
            "activity": document_service.recent_activity(8),
        }
    )