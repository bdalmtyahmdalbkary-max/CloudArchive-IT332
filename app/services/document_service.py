"""Document service: the single place that knows the archive's data shape.

Routes never talk to S3 directly for listing or lookup; they come here. That
keeps validation, key layout and response shaping in one module, and makes the
"metadata lives in S3" decision explicit instead of scattered.

A small in-process cache of recent activity is kept for the dashboard's "last
operations" feed. It is deliberately not the source of truth: the archive itself
is always read from S3, so a node restart loses only a cosmetic feed, never a
document.
"""

import logging
import threading
from collections import deque
from datetime import datetime, timezone

from app.config import Config
from app.services.s3_service import (
    DocumentNotFound,
    S3Service,
    StorageUnavailable,
    new_document_id,
    utc_now_iso,
)
from app.utils.validators import ValidationError, clean_category, clean_document_id, clean_text

logger = logging.getLogger(__name__)


class DocumentService:
    def __init__(self) -> None:
        self._activity_lock = threading.Lock()
        self._activity: deque[dict] = deque(maxlen=25)

    # --- activity feed ----------------------------------------------------

    def _record_activity(self, kind: str, label: str, node_id: str) -> None:
        with self._activity_lock:
            self._activity.appendleft(
                {"kind": kind, "label": label, "node": node_id, "at": utc_now_iso()}
            )

    def recent_activity(self, limit: int = 10) -> list[dict]:
        with self._activity_lock:
            return list(self._activity)[:limit]

    # --- create -----------------------------------------------------------

    def create(
        self,
        *,
        file_stream,
        filename: str,
        content_type: str,
        extension: str,
        size_bytes: int,
        name: str,
        description: str,
        category: str,
        node_id: str,
    ) -> dict:
        """Store bytes then metadata, and prove the bytes landed before reporting success.

        Order matters: the metadata record is written only after the object is
        verified, so a failed upload never leaves an archive entry pointing at a
        key that does not exist.
        """
        title = clean_text(name, "Document name", 120) or filename
        description = clean_text(description, "Description", 500)
        category = clean_category(category)

        service = S3Service()
        doc_id = new_document_id()
        key = service.document_key(doc_id, filename)

        service.put_document(file_stream, key, content_type)
        proof = service.head_document(key)

        if proof["size"] != size_bytes:
            logger.error(
                "Size mismatch for %s: stored=%s sent=%s", key, proof["size"], size_bytes
            )
            # The object exists but is not what we sent; remove it so the archive
            # never exposes a truncated file.
            try:
                service.delete_document(key)
            except StorageUnavailable:
                logger.error("Could not roll back mismatched object %s", key)
            raise StorageUnavailable(
                "unknown", f"stored size {proof['size']} != uploaded {size_bytes}"
            )

        record = {
            "id": doc_id,
            "name": title,
            "description": description,
            "category": category,
            "filename": filename,
            "extension": extension,
            "content_type": content_type,
            "size_bytes": proof["size"],
            "etag": proof["etag"],
            "encryption": proof.get("encryption"),
            "storage": "AWS S3",
            "bucket": service.bucket,
            "object_key": key,
            "uploaded_at": utc_now_iso(),
            "uploaded_by_node": node_id,
        }

        try:
            service.put_metadata(doc_id, record)
        except StorageUnavailable:
            # Bytes are in S3 but no record points at them: clean up rather than
            # leave an orphan the archive cannot list or delete.
            logger.error("Metadata write failed for %s; removing object", doc_id)
            try:
                service.delete_document(key)
            except StorageUnavailable:
                logger.error("Could not roll back object %s after metadata failure", key)
            raise

        self._record_activity("upload", title, node_id)
        return record

    # --- read -------------------------------------------------------------

    def get(self, doc_id: str) -> dict:
        return S3Service().get_metadata(clean_document_id(doc_id))

    def list(
        self,
        *,
        search: str = "",
        category: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> list[dict]:
        records = S3Service().list_metadata()

        needle = search.strip().lower()
        category = category.strip()
        date_from = date_from.strip()
        date_to = date_to.strip()

        def matches(record: dict) -> bool:
            if category and record.get("category") != category:
                return False
            if needle:
                haystack = " ".join(
                    str(record.get(field, ""))
                    for field in ("name", "filename", "description", "category")
                ).lower()
                if needle not in haystack:
                    return False
            stamp = str(record.get("uploaded_at", ""))[:10]
            if date_from and stamp < date_from:
                return False
            if date_to and stamp > date_to:
                return False
            return True

        selected = [record for record in records if matches(record)]
        selected.sort(key=lambda record: record.get("uploaded_at", ""), reverse=True)
        return selected

    def summary(self) -> dict:
        """Aggregates for the dashboard, computed from the real archive."""
        records = S3Service().list_metadata()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        total_bytes = sum(int(record.get("size_bytes", 0)) for record in records)
        categories: dict[str, int] = {}
        for record in records:
            label = record.get("category") or "Other"
            categories[label] = categories.get(label, 0) + 1

        return {
            "total_documents": len(records),
            "uploaded_today": sum(
                1 for record in records if str(record.get("uploaded_at", "")).startswith(today)
            ),
            "total_bytes": total_bytes,
            "categories": categories,
        }

    # --- access -----------------------------------------------------------

    def access_url(self, doc_id: str, disposition: str = "inline") -> dict:
        """Mint a short-lived URL. The object stays private in S3."""
        record = self.get(doc_id)
        service = S3Service()
        filename = record.get("filename") or "document"
        try:
            url = service.presigned_url(
                record["object_key"],
                filename=filename if disposition == "attachment" else None,
            )
        except StorageUnavailable as exc:
            # The document exists; only the link could not be minted.
            logger.warning("Presign failed for %s: %s", doc_id, exc.detail)
            return {"url": None, "available": False, "document": record, "reason": exc.reason}
        return {"url": url, "available": True, "document": record, "reason": None}

    # --- delete -----------------------------------------------------------

    def delete(self, doc_id: str, node_id: str) -> dict:
        """Delete metadata first, then bytes.

        If the object delete fails afterwards, the archive no longer references
        it, so the visible state stays consistent; the orphan is logged.
        """
        record = self.get(doc_id)
        service = S3Service()
        service.delete_metadata(doc_id)

        removed_bytes = True
        try:
            service.delete_document(record["object_key"])
        except StorageUnavailable as exc:
            removed_bytes = False
            logger.error(
                "Metadata removed but object %s not deleted: %s", record["object_key"], exc.detail
            )

        self._record_activity("delete", record.get("name", doc_id), node_id)
        return {"id": doc_id, "object_removed": removed_bytes, "document": record}

    # --- seed (demo only) -------------------------------------------------

    def seed_if_empty(self, node_id: str) -> int:
        """Create a few real documents so a fresh bucket is not a blank screen.

        These are actual S3 objects with real bytes, not mock rows: they can be
        viewed, downloaded and deleted like any upload. Only runs when the
        archive is empty, so it never duplicates or overwrites user data.
        """
        service = S3Service()
        if service.list_metadata():
            return 0

        samples = [
            {
                "name": "Quarterly Financial Report",
                "description": "Budget, spend and forecast for the current quarter.",
                "category": "Reports",
                "filename": "quarterly-report.txt",
                "body": b"CloudArchive sample: quarterly financial report.\n",
            },
            {
                "name": "Service Agreement 2026",
                "description": "Signed cloud services agreement and renewal terms.",
                "category": "Contracts",
                "filename": "service-agreement.txt",
                "body": b"CloudArchive sample: service agreement.\n",
            },
            {
                "name": "Invoice 1042",
                "description": "Hosting and storage invoice for the current month.",
                "category": "Invoices",
                "filename": "invoice-1042.csv",
                "body": b"item,amount\ns3 storage,12.40\nec2 compute,31.20\n",
            },
        ]

        created = 0
        for sample in samples:
            import io

            body = sample["body"]
            self.create(
                file_stream=io.BytesIO(body),
                filename=sample["filename"],
                content_type="text/plain" if sample["filename"].endswith(".txt") else "text/csv",
                extension=sample["filename"][sample["filename"].rfind(".") :],
                size_bytes=len(body),
                name=sample["name"],
                description=sample["description"],
                category=sample["category"],
                node_id=node_id,
            )
            created += 1
        logger.info("Seeded %d sample documents (bucket was empty)", created)
        return created


document_service = DocumentService()

__all__ = [
    "DocumentService",
    "document_service",
    "DocumentNotFound",
    "StorageUnavailable",
    "ValidationError",
]