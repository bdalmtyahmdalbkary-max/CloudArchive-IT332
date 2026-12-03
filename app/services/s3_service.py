"""S3 integration for document bytes and document metadata.

Credentials are never supplied in code. boto3 walks its default provider chain
and, on EC2, obtains rotating temporary credentials from the instance role via
IMDSv2.

Two object families live in one bucket:

* ``documents/<doc_id>/<safe name>``  — the original bytes
* ``meta/<doc_id>.json``              — the metadata record, written by the node
  that accepted the upload

Metadata is stored in S3 rather than only in process memory for one reason:
the two nodes are independent containers, and a document uploaded through
node 2 must still be listed and downloadable through node 1. A local dict would
make the second node appear to have lost the file. S3 is the shared state the
assignment expects the upload to be decoupled into.

Failures are classified instead of flattened, because "S3 is down" and "the IAM
role cannot write here" need different fixes.
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

import boto3
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    PartialCredentialsError,
)

from app.config import Config

logger = logging.getLogger(__name__)

REASON_CONNECTIVITY = "connectivity"
REASON_CREDENTIALS = "no_credentials"
REASON_BUCKET_MISSING = "bucket_missing"
REASON_ACCESS_DENIED = "access_denied"
REASON_NOT_FOUND = "not_found"
REASON_UNKNOWN = "unknown"

_DENIED_CODES = {
    "AccessDenied",
    "AllAccessDisabled",
    "InvalidAccessKeyId",
    "SignatureDoesNotMatch",
    "403",
}
_MISSING_CODES = {"NoSuchBucket", "NoSuchKey", "404", "NotFound"}


class StorageUnavailable(Exception):
    """Raised when S3 cannot be used; routes translate this into HTTP 503."""

    def __init__(self, reason: str = REASON_UNKNOWN, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail or reason


class DocumentNotFound(Exception):
    """The requested document id has no metadata object."""


def classify(exc: BaseException) -> str:
    """Map a boto exception onto a stable, non-sensitive reason code."""
    if isinstance(exc, (NoCredentialsError, PartialCredentialsError)):
        return REASON_CREDENTIALS
    if isinstance(exc, (ConnectTimeoutError, EndpointConnectionError)):
        return REASON_CONNECTIVITY
    if isinstance(exc, ClientError):
        code = str(exc.response.get("Error", {}).get("Code", ""))
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code in _DENIED_CODES or status == 403:
            return REASON_ACCESS_DENIED
        if code in _MISSING_CODES or status == 404:
            return REASON_NOT_FOUND
        if status is not None and int(status) >= 500:
            return REASON_CONNECTIVITY
        return REASON_UNKNOWN
    if isinstance(exc, BotoCoreError):
        return REASON_CONNECTIVITY
    return REASON_UNKNOWN


def _client_kwargs() -> dict:
    """Arguments shared by the S3 and STS clients.

    No static access-key or secret-key argument is ever passed: boto3's default
    provider chain is exactly what lets the EC2 instance role supply rotating
    credentials. The only optional key is ``endpoint_url``, used by the local
    S3-compatible verification server and rejected in production.
    """
    kwargs: dict = {"region_name": Config.S3_REGION}
    if Config.S3_ENDPOINT_URL:
        kwargs["endpoint_url"] = Config.S3_ENDPOINT_URL
    return kwargs


class S3Service:
    def __init__(self) -> None:
        self.bucket = Config.S3_BUCKET
        try:
            self._client = boto3.client("s3", **_client_kwargs())
        except Exception as exc:  # noqa: BLE001
            raise StorageUnavailable(classify(exc), f"cannot create S3 client: {exc}") from exc

    # --- key layout --------------------------------------------------------

    @staticmethod
    def document_key(doc_id: str, safe_name: str) -> str:
        return f"{Config.DOC_PREFIX}{doc_id}/{safe_name}"

    @staticmethod
    def meta_key(doc_id: str) -> str:
        return f"{Config.META_PREFIX}{doc_id}.json"

    # --- documents --------------------------------------------------------

    def put_document(self, file_stream, key: str, content_type: str) -> None:
        if not self.bucket:
            raise StorageUnavailable(REASON_BUCKET_MISSING, "S3_BUCKET is not configured")
        try:
            self._client.upload_fileobj(
                file_stream,
                self.bucket,
                key,
                ExtraArgs={"ContentType": content_type, "ServerSideEncryption": "AES256"},
            )
        except (BotoCoreError, ClientError) as exc:
            reason = classify(exc)
            logger.error("S3 upload failed (reason=%s) key=%s: %s", reason, key, exc)
            raise StorageUnavailable(reason, str(exc)) from exc

    def head_document(self, key: str) -> dict:
        """Read the stored object's metadata back — this is the upload proof."""
        try:
            head = self._client.head_object(Bucket=self.bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            reason = classify(exc)
            logger.error("S3 head failed (reason=%s) key=%s: %s", reason, key, exc)
            if reason == REASON_NOT_FOUND:
                raise DocumentNotFound(key) from exc
            raise StorageUnavailable(reason, str(exc)) from exc
        return {
            "size": int(head.get("ContentLength", 0)),
            "etag": str(head.get("ETag", "")).strip('"'),
            "encryption": head.get("ServerSideEncryption"),
            "content_type": head.get("ContentType"),
        }

    def delete_document(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable(classify(exc), str(exc)) from exc

    # --- metadata ---------------------------------------------------------

    def put_metadata(self, doc_id: str, record: dict) -> None:
        try:
            self._client.put_object(
                Bucket=self.bucket,
                Key=self.meta_key(doc_id),
                Body=json.dumps(record, ensure_ascii=False).encode("utf-8"),
                ContentType="application/json",
                ServerSideEncryption="AES256",
            )
        except (BotoCoreError, ClientError) as exc:
            reason = classify(exc)
            logger.error("Metadata write failed (reason=%s) doc=%s: %s", reason, doc_id, exc)
            raise StorageUnavailable(reason, str(exc)) from exc

    def get_metadata(self, doc_id: str) -> dict:
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=self.meta_key(doc_id))
            payload = response["Body"].read()
        except (BotoCoreError, ClientError) as exc:
            reason = classify(exc)
            if reason == REASON_NOT_FOUND:
                raise DocumentNotFound(doc_id) from exc
            raise StorageUnavailable(reason, str(exc)) from exc
        try:
            return json.loads(payload)
        except json.JSONDecodeError as exc:
            raise StorageUnavailable(REASON_UNKNOWN, f"corrupt metadata for {doc_id}") from exc

    def list_metadata(self) -> list[dict]:
        """List every metadata record under the prefix.

        One page is 1000 keys, which is far above a course project's volume, but
        pagination is implemented rather than assumed so a growing bucket cannot
        silently truncate the document list.
        """
        records: list[dict] = []
        try:
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=Config.META_PREFIX):
                for item in page.get("Contents", []):
                    key = item["Key"]
                    if not key.endswith(".json"):
                        continue
                    try:
                        body = self._client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
                        records.append(json.loads(body))
                    except (BotoCoreError, ClientError, json.JSONDecodeError) as exc:
                        # One unreadable record must not hide the rest of the archive.
                        logger.warning("Skipping unreadable metadata %s: %s", key, exc)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable(classify(exc), str(exc)) from exc
        return records

    def delete_metadata(self, doc_id: str) -> None:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=self.meta_key(doc_id))
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailable(classify(exc), str(exc)) from exc

    # --- access -----------------------------------------------------------

    def presigned_url(self, key: str, expires: int = 900, filename: Optional[str] = None) -> str:
        params = {"Bucket": self.bucket, "Key": key}
        if filename:
            # Forces a download name instead of the opaque key.
            params["ResponseContentDisposition"] = f'attachment; filename="{filename}"'
        try:
            return self._client.generate_presigned_url(
                "get_object", Params=params, ExpiresIn=expires
            )
        except (BotoCoreError, ClientError) as exc:
            logger.error("Presign failed for key=%s: %s", key, exc)
            raise StorageUnavailable(classify(exc), str(exc)) from exc

    # --- health -----------------------------------------------------------

    def health(self) -> dict:
        """Readiness probe: is the bucket reachable and who are we?"""
        if not self.bucket:
            return {
                "connected": False,
                "bucket": "",
                "reason": REASON_BUCKET_MISSING,
                "credential_source": "unavailable",
            }
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except (BotoCoreError, ClientError) as exc:
            reason = classify(exc)
            logger.warning("S3 health failed (reason=%s): %s", reason, exc)
            return {
                "connected": False,
                "bucket": self.bucket,
                "reason": reason,
                "credential_source": "unknown",
            }

        try:
            identity = boto3.client("sts", **_client_kwargs()).get_caller_identity()
            arn = identity.get("Arn", "")
            source = "instance-role" if ":assumed-role/" in arn else "provider-chain"
        except (BotoCoreError, ClientError):
            source = "unknown"
        return {"connected": True, "bucket": self.bucket, "reason": None, "credential_source": source}


def new_document_id() -> str:
    """Stable, collision-free id used in both the key and the metadata record."""
    return f"doc_{uuid.uuid4().hex[:12]}"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")