"""Flask-facing configuration object.

The rules themselves live in :mod:`app.settings`, which has no Flask dependency.
This module only maps the environment onto class attributes for
``app.config.from_object``, so a deployment checker can validate a production
environment without Flask being installed.

AWS credentials are deliberately absent: boto3 resolves them from the EC2
instance profile through its default provider chain, so no key ever enters the
codebase or the image.
"""

from __future__ import annotations

from app.settings import (
    MIN_TOKEN_LENGTH,
    TOKEN_PLACEHOLDERS,
    is_production,
    load,
    parse_peer_priorities,
    parse_peers,
    token_is_weak,
    validate as validate_settings,
)

_SETTINGS = load()

__all__ = [
    "Config",
    "MIN_TOKEN_LENGTH",
    "TOKEN_PLACEHOLDERS",
    "_peer_list",
    "_peer_priorities",
]


def _peer_list() -> list[str]:
    import os

    return parse_peers(os.environ.get("PEERS", ""))


def _peer_priorities() -> dict[str, int]:
    import os

    return parse_peer_priorities(os.environ.get("PEER_PRIORITIES", ""))


def _as_text(value) -> str:
    return ",".join(value) if isinstance(value, (list, tuple)) else str(value or "")


def _as_pairs(value) -> str:
    if isinstance(value, dict):
        return ",".join(f"{key}={item}" for key, item in value.items())
    return str(value or "")


class Config:
    # "development" (local, tests) or "production" (EC2).
    ENVIRONMENT = _SETTINGS["ENVIRONMENT"]

    NODE_ID = _SETTINGS["NODE_ID"]
    NODE_PRIORITY = _SETTINGS["NODE_PRIORITY"]
    NODE_PORT = _SETTINGS["NODE_PORT"]

    PEERS = _SETTINGS["PEERS"]
    PEER_PRIORITIES = _SETTINGS["PEER_PRIORITIES"]

    S3_BUCKET = _SETTINGS["S3_BUCKET"]
    S3_REGION = _SETTINGS["S3_REGION"]
    # Optional override for local verification against an S3-compatible server
    # (see scripts/verify_upload_s3.py). Empty in every real deployment, where
    # boto3 must resolve the genuine AWS endpoint. Production refuses to boot
    # with it set, so a misconfiguration cannot silently redirect stored files.
    S3_ENDPOINT_URL = _SETTINGS["S3_ENDPOINT_URL"]
    DOC_PREFIX = _SETTINGS["DOC_PREFIX"]
    META_PREFIX = _SETTINGS["META_PREFIX"]

    # Heartbeat timing. The failure timeout must be a clear multiple of the
    # interval so one delayed packet cannot trigger a false election.
    HEARTBEAT_INTERVAL = _SETTINGS["HEARTBEAT_INTERVAL"]
    FAILURE_TIMEOUT = _SETTINGS["FAILURE_TIMEOUT"]
    # An election that cannot converge must not block the node forever.
    ELECTION_TIMEOUT = _SETTINGS["ELECTION_TIMEOUT"]

    # Shared secret for node-to-node frames (/internal/*).
    INTERNAL_TOKEN = _SETTINGS["INTERNAL_TOKEN"]
    # Separate secret for operator routes (/api/admin/*, manual election).
    # Defaults to INTERNAL_TOKEN so a single generated secret is enough, while a
    # deployment that wants a distinct operator credential can set ADMIN_TOKEN.
    ADMIN_TOKEN = _SETTINGS["ADMIN_TOKEN"] or _SETTINGS["INTERNAL_TOKEN"]

    MAX_CONTENT_LENGTH = _SETTINGS["MAX_UPLOAD_MB"] * 1024 * 1024
    ALLOWED_EXTENSIONS = {
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".txt", ".csv", ".json", ".md", ".rtf",
        ".png", ".jpg", ".jpeg", ".webp", ".zip",
    }
    CATEGORIES = ("Reports", "Contracts", "Invoices", "Research", "Other")

    @classmethod
    def is_production(cls) -> bool:
        return is_production(cls.ENVIRONMENT)

    @classmethod
    def token_is_weak(cls) -> bool:
        return token_is_weak(cls.INTERNAL_TOKEN)

    @classmethod
    def validate(cls) -> list[str]:
        """Return human-readable configuration problems (empty when valid)."""
        return validate_settings(
            {
                "ENVIRONMENT": cls.ENVIRONMENT,
                "S3_BUCKET": cls.S3_BUCKET,
                "S3_ENDPOINT_URL": cls.S3_ENDPOINT_URL,
                "PEERS": _as_text(cls.PEERS),
                "PEER_PRIORITIES": _as_pairs(cls.PEER_PRIORITIES),
                "INTERNAL_TOKEN": cls.INTERNAL_TOKEN,
                "HEARTBEAT_INTERVAL_SECONDS": str(cls.HEARTBEAT_INTERVAL),
                "FAILURE_TIMEOUT_SECONDS": str(cls.FAILURE_TIMEOUT),
            }
        )