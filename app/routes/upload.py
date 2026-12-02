"""POST /api/upload — validated, threaded upload into S3 with metadata proof.

The upload is complete when the object is verified in S3 and its metadata record
is written. Everything after that (the presigned link) is best-effort: a failure
there must not turn a stored document into an error, or the user would upload it
twice.
"""

import logging
import time

from flask import Blueprint, jsonify, request

from app.distributed.node import node_state
from app.services.document_service import document_service
from app.services.s3_service import (
    REASON_ACCESS_DENIED,
    REASON_BUCKET_MISSING,
    REASON_CONNECTIVITY,
    REASON_CREDENTIALS,
    DocumentNotFound,
    StorageUnavailable,
)
from app.utils.validators import ValidationError, validate_upload

logger = logging.getLogger(__name__)

upload_bp = Blueprint("upload", __name__)

_STORAGE_MESSAGES = {
    REASON_CONNECTIVITY: "S3 is temporarily unreachable; retry shortly.",
    REASON_CREDENTIALS: "The service could not obtain AWS credentials; check the EC2 instance role.",
    REASON_BUCKET_MISSING: "The configured storage bucket is not available; check S3_BUCKET.",
    REASON_ACCESS_DENIED: "The instance role is not allowed to use this bucket; check the IAM policy.",
}


def _storage_failure(exc: StorageUnavailable, action: str):
    """Log the real cause and return a safe response body."""
    logger.error("%s failed (reason=%s): %s", action, exc.reason, exc.detail)
    return (
        jsonify(
            {
                "success": False,
                "error": "storage_unavailable",
                "reason": exc.reason,
                "message": _STORAGE_MESSAGES.get(
                    exc.reason, "Object storage is temporarily unavailable; retry."
                ),
            }
        ),
        503,
    )


@upload_bp.post("/api/upload")
def upload_document():
    """Accept multipart form-data under the field name ``file``."""
    incoming = request.files.get("file")
    if incoming is None:
        return (
            jsonify(
                {
                    "success": False,
                    "error": "missing_file",
                    "message": "Send a multipart field named 'file'.",
                }
            ),
            400,
        )

    # Measure the payload instead of trusting Content-Length.
    incoming.stream.seek(0, 2)
    size_bytes = incoming.stream.tell()
    incoming.stream.seek(0)

    try:
        safe_name, content_type, extension = validate_upload(
            incoming.filename or "", size_bytes
        )
    except ValidationError as exc:
        logger.info("Rejected upload '%s': %s", incoming.filename, exc.message)
        return (
            jsonify({"success": False, "error": "validation_failed", "message": exc.message}),
            exc.status_code,
        )

    started = time.time()
    try:
        record = document_service.create(
            file_stream=incoming.stream,
            filename=safe_name,
            content_type=content_type,
            extension=extension,
            size_bytes=size_bytes,
            name=request.form.get("name", ""),
            description=request.form.get("description", ""),
            category=request.form.get("category", ""),
            node_id=node_state.node_id(),
        )
    except ValidationError as exc:
        return (
            jsonify({"success": False, "error": "validation_failed", "message": exc.message}),
            exc.status_code,
        )
    except StorageUnavailable as exc:
        return _storage_failure(exc, "Upload")
    except DocumentNotFound as exc:
        logger.error("Verification lost the object mid-upload: %s", exc)
        return (
            jsonify(
                {
                    "success": False,
                    "error": "verification_failed",
                    "message": "The stored object could not be verified.",
                }
            ),
            500,
        )

    node_state.count_upload()

    # Best-effort link: the document is stored, so a presign failure is a warning.
    link = document_service.access_url(record["id"], disposition="inline")
    elapsed_ms = int((time.time() - started) * 1000)

    body = {
        "success": True,
        "message": "Document uploaded successfully",
        "document": {
            "id": record["id"],
            "filename": record["filename"],
            "name": record["name"],
            "description": record["description"],
            "category": record["category"],
            "extension": record["extension"],
            "size_bytes": record["size_bytes"],
            "uploaded_at": record["uploaded_at"],
            "storage": record["storage"],
            "bucket": record["bucket"],
            "object_key": record["object_key"],
            "etag": record["etag"],
            "encryption": record["encryption"],
            "uploaded_by_node": record["uploaded_by_node"],
            "url": link["url"],
            "url_available": link["available"],
            # The header is set by after_request; echoing it here keeps the JSON
            # self-contained for scripts that only read the body.
            "served_by": request.headers.get("X-Served-By", node_state.node_id()),
        },
        "verification": "head_object metadata matched the uploaded byte count",
        "elapsed_ms": elapsed_ms,
    }
    if not link["available"]:
        body["warning"] = "Document stored, but the access link could not be generated yet."

    logger.info(
        "Uploaded %s (%s bytes) as %s on node %s",
        record["filename"],
        record["size_bytes"],
        record["id"],
        node_state.node_id(),
    )
    return jsonify(body), 201