"""CloudArchive configuration.

Everything is read from the environment at import time. AWS credentials are
deliberately absent: boto3 resolves them from the EC2 instance profile through
its default provider chain, so no key ever enters the codebase or the image.

Values that are easy to get wrong are validated at startup rather than failing
later with an obscure error:

* ``S3_BUCKET``       must be set and must be a legal S3 name.
* ``PEER_PRIORITIES`` must describe every peer, because the Bully algorithm
  compares priorities. Without them the comparison degenerates to "everyone
  believes they are the highest" and every node elects itself.
* ``INTERNAL_TOKEN``  must be a real secret in production. The placeholder from
  ``.env.example`` is rejected there.

``ENVIRONMENT`` selects the rule set: development only warns (so tests and
single-node runs stay usable), production refuses to boot.
"""

import os
import re

TOKEN_PLACEHOLDERS = {
    "",
    "change-me",
    "change-me-to-a-long-random-string",
    "changeme",
    "secret",
    "test-token",
    "token",
    "password",
    "internal-token",
}

MIN_TOKEN_LENGTH = 32

_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_IP_LIKE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _peer_list() -> list[str]:
    return [peer.strip() for peer in os.environ.get("PEERS", "").split(",") if peer.strip()]


def _peer_priorities() -> dict[str, int]:
    """Parse ``http://node2:5000=20,http://node3:5000=30`` into a mapping."""
    raw = os.environ.get("PEER_PRIORITIES", "").strip()
    mapping: dict[str, int] = {}
    if not raw:
        return mapping
    for chunk in raw.split(","):
        item = chunk.strip()
        if not item:
            continue
        key, _, value = item.partition("=")
        try:
            mapping[key.strip()] = int(value.strip())
        except ValueError:
            continue
    return mapping


class Config:
    # "development" (local, tests) or "production" (EC2).
    ENVIRONMENT = os.environ.get("ENVIRONMENT", "development").strip().lower()

    NODE_ID = os.environ.get("NODE_ID", "1")
    NODE_PRIORITY = _int("NODE_PRIORITY", 10)
    NODE_PORT = _int("NODE_PORT", 5000)

    PEERS = _peer_list()
    PEER_PRIORITIES = _peer_priorities()

    S3_BUCKET = os.environ.get("S3_BUCKET", "")
    S3_REGION = os.environ.get("AWS_REGION", "us-east-1")
    # Optional override for local verification against an S3-compatible server
    # (see scripts/verify_upload_s3.py). Empty in every real deployment, where
    # boto3 must resolve the genuine AWS endpoint. Production refuses to boot
    # with it set, so a misconfiguration cannot silently redirect stored files.
    S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "").strip()
    DOC_PREFIX = os.environ.get("S3_DOC_PREFIX", "documents/")
    META_PREFIX = os.environ.get("S3_META_PREFIX", "meta/")

    # Heartbeat timing. The failure timeout must be a clear multiple of the
    # interval so one delayed packet cannot trigger a false election.
    HEARTBEAT_INTERVAL = _int("HEARTBEAT_INTERVAL_SECONDS", 2)
    FAILURE_TIMEOUT = _int("FAILURE_TIMEOUT_SECONDS", 6)
    # An election that cannot converge must not block the node forever.
    ELECTION_TIMEOUT = _int("ELECTION_TIMEOUT_SECONDS", 8)

    INTERNAL_TOKEN = os.environ.get("INTERNAL_TOKEN", "").strip()

    MAX_CONTENT_LENGTH = _int("MAX_UPLOAD_MB", 25) * 1024 * 1024
    ALLOWED_EXTENSIONS = {
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".txt", ".csv", ".json", ".md", ".rtf",
        ".png", ".jpg", ".jpeg", ".webp", ".zip",
    }
    CATEGORIES = ("Reports", "Contracts", "Invoices", "Research", "Other")

    @classmethod
    def is_production(cls) -> bool:
        return cls.ENVIRONMENT in {"production", "prod"}

    @classmethod
    def token_is_weak(cls) -> bool:
        token = (cls.INTERNAL_TOKEN or "").strip()
        return token.lower() in TOKEN_PLACEHOLDERS or len(token) < MIN_TOKEN_LENGTH

    @classmethod
    def validate(cls) -> list[str]:
        """Return human-readable configuration problems (empty when valid)."""
        problems: list[str] = []

        if not cls.S3_BUCKET:
            problems.append("S3_BUCKET is empty — create the bucket and set it in .env")
        elif not _BUCKET_NAME.match(cls.S3_BUCKET) or _IP_LIKE.match(cls.S3_BUCKET):
            problems.append(
                f"S3_BUCKET '{cls.S3_BUCKET}' is not a legal S3 bucket name "
                "(3-63 chars, lowercase letters/digits/dots/hyphens, no IP address)"
            )

        if cls.PEERS and not cls.PEER_PRIORITIES:
            problems.append(
                "PEER_PRIORITIES is empty — set it to e.g. 'http://node2:5000=20' so the "
                "Bully algorithm can compare priorities"
            )

        for peer in cls.PEERS:
            if peer not in cls.PEER_PRIORITIES:
                problems.append(f"PEER_PRIORITIES is missing an entry for peer '{peer}'")

        if cls.FAILURE_TIMEOUT < cls.HEARTBEAT_INTERVAL * 2:
            problems.append(
                f"FAILURE_TIMEOUT_SECONDS ({cls.FAILURE_TIMEOUT}) should be at least twice "
                f"HEARTBEAT_INTERVAL_SECONDS ({cls.HEARTBEAT_INTERVAL})"
            )

        if cls.PEERS and not cls.INTERNAL_TOKEN:
            problems.append(
                "INTERNAL_TOKEN is empty — /internal/* endpoints would be reachable by any "
                "process on the Docker network"
            )

        if cls.is_production() and cls.S3_ENDPOINT_URL:
            problems.append(
                "S3_ENDPOINT_URL is set — that override exists only for local "
                "verification and would redirect real uploads away from AWS"
            )

        if cls.is_production() and cls.token_is_weak():
            problems.append(
                "INTERNAL_TOKEN is missing, a documented placeholder, or shorter than "
                f"{MIN_TOKEN_LENGTH} characters — generate one with 'openssl rand -hex 32'"
            )

        return problems