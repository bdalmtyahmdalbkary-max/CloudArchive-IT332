"""Upload endpoints: the official ``POST /upload`` and the UI alias ``POST /api/upload``.

Both endpoints run exactly the same storage pipeline — validate, stream to S3,
read the object back, write the metadata record — so a document uploaded through
either path is identical in the bucket and visible from both nodes.

They differ only in their HTTP contract, and that difference is deliberate:

* ``POST /upload``      is the endpoint named by the assignment. It returns
  ``200`` on success and ``400`` for *any* invalid request (missing file, wrong
  extension, empty file, oversized file), with a precise ``code`` field so the
  caller still knows what failed.
* ``POST /api/upload``  is what the web interface calls. It keeps the more
  precise REST semantics used by the UI and the test suite (``201`` created,
  ``413`` too large, ``415`` unsupported type).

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

# Maps a precise validator status onto the coarse code reported by /upload.
_VALIDATION_CODES = {
    400: "invalid_request",
    413: "file_too_large",
    415: "unsupported_file_type",
}


def _measure(incoming) -> int:
    """Return the payload's byte count without trusting Content-Length."""
    incoming.stream.seek(0, 2)
    size_bytes = incoming.stream.tell()
    incoming.stream.seek(0)
    return size_bytes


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


def _validation_failure(exc: ValidationError, official_contract: bool):
    """Return 400 on /upload, the precise 400/413/415 on /api/upload."""
    status = 400 if official_contract else exc.status_code
    body = {
        "success": False,
        "error": "validation_failed",
        "code": _VALIDATION_CODES.get(exc.status_code, "invalid_request"),
        "message": exc.message,
    }
    return jsonify(body), status


def _safe_link(doc_id: str) -> dict:
    """Mint the access URL; a presign problem must not fail a stored upload."""
    try:
        return document_service.access_url(doc_id, disposition="inline")
    except Exception as exc:  # noqa: BLE001 - the bytes are already stored
        logger.warning("Could not mint a link for %s: %s", doc_id, exc)
        return {"url": None, "available": False, "reason": "unknown", "document": None}


def _store(official_contract: bool):
    incoming = request.files.get("file")
    if incoming is None:
        return (
            jsonify(
                {
                    "success": False,
                    "error": "missing_file",
                    "code": "missing_file",
                    "message": "Send a multipart field named 'file'.",
                }
            ),
            400,
        )

    size_bytes = _measure(incoming)

    try:
        safe_name, content_type, extension = validate_upload(
            incoming.filename or "", size_bytes
        )
    except ValidationError as exc:
        logger.info("Rejected upload '%s': %s", incoming.filename, exc.message)
        return _validation_failure(exc, official_contract)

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
        return _validation_failure(exc, official_contract)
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

    link = _safe_link(record["id"])
    elapsed_ms = int((time.time() - started) * 1000)

    body = {
        "success": True,
        "message": "Document uploaded successfully",
        # The assignment asks for the file link in the upload response; it is
        # surfaced at the top level as well as inside the document record.
        "url": link["url"],
        "url_available": link["available"],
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
        "Uploaded %s (%s bytes) as %s on node %s via %s",
        record["filename"],
        record["size_bytes"],
        record["id"],
        node_state.node_id(),
        request.path,
    )
    return jsonify(body), 200 if official_contract else 201


@upload_bp.post("/upload")
def upload_official():
    """Official endpoint required by the assignment: 200 on success, 400 on bad input."""
    return _store(official_contract=True)


@upload_bp.post("/api/upload")
def upload_document():
    """UI endpoint (kept so existing pages and clients keep working).

    Accepts the same multipart form-data under the field name ``file`` and
    returns ``201`` because a new document resource was created.
    """
    return _store(official_contract=False)