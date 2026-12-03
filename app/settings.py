"""Environment-backed settings and their validation rules.

This module deliberately imports nothing from Flask. Deployment tooling must be
able to prove that a production environment is *rejected* before any Flask app
object exists; when the rules lived in ``app/config.py`` and the checker imported
``app.config``, Python imported the ``app`` package, which pulled in Flask and
made a configuration check depend on a web server being installed.

So the rules live here, as plain functions over an explicit mapping, and
``app.config.Config`` is the thin Flask-facing view on top of them. A checker can
therefore call :func:`validate_environment` directly with ``os.environ``.
"""

from __future__ import annotations

import os
import re
from typing import Mapping, MutableMapping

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
    "replace-this-with-a-long-random-token-at-least-32-chars",
}

MIN_TOKEN_LENGTH = 32

_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_IP_LIKE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")

PRODUCTION_ENVIRONMENTS = {"production", "prod"}


def as_int(value: str | None, default: int) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def parse_peers(raw: str) -> list[str]:
    return [peer.strip() for peer in raw.split(",") if peer.strip()]


def parse_peer_priorities(raw: str) -> dict[str, int]:
    """Parse ``http://node2:5000=20,http://node3:5000=30`` into a mapping."""
    mapping: dict[str, int] = {}
    for chunk in (raw or "").split(","):
        item = chunk.strip()
        if not item:
            continue
        key, _, value = item.partition("=")
        try:
            mapping[key.strip()] = int(value.strip())
        except ValueError:
            continue
    return mapping


def is_production(environment: str) -> bool:
    return (environment or "").strip().lower() in PRODUCTION_ENVIRONMENTS


def token_is_weak(token: str) -> bool:
    value = (token or "").strip()
    return value.lower() in TOKEN_PLACEHOLDERS or len(value) < MIN_TOKEN_LENGTH


def validate(values: Mapping[str, str]) -> list[str]:
    """Return human-readable configuration problems (empty when valid).

    ``values`` is an ordinary mapping so the same rules can be exercised against
    ``os.environ`` without importing Flask or instantiating the application.
    """
    get = values.get
    problems: list[str] = []

    environment = str(get("ENVIRONMENT") or "development")
    bucket = str(get("S3_BUCKET") or "").strip()
    endpoint_override = str(get("S3_ENDPOINT_URL") or "").strip()
    peers = parse_peers(str(get("PEERS") or ""))
    priorities = parse_peer_priorities(str(get("PEER_PRIORITIES") or ""))
    token = str(get("INTERNAL_TOKEN") or "").strip()
    heartbeat = as_int(get("HEARTBEAT_INTERVAL_SECONDS"), 2)
    failure_timeout = as_int(get("FAILURE_TIMEOUT_SECONDS"), 6)

    if not bucket:
        problems.append("S3_BUCKET is empty — create the bucket and set it in .env")
    elif not _BUCKET_NAME.match(bucket) or _IP_LIKE.match(bucket):
        problems.append(
            f"S3_BUCKET '{bucket}' is not a legal S3 bucket name "
            "(3-63 chars, lowercase letters/digits/dots/hyphens, no IP address)"
        )

    if peers and not priorities:
        problems.append(
            "PEER_PRIORITIES is empty — set it to e.g. 'http://node2:5000=20' so the "
            "Bully algorithm can compare priorities"
        )

    for peer in peers:
        if peer not in priorities:
            problems.append(f"PEER_PRIORITIES is missing an entry for peer '{peer}'")

    if failure_timeout < heartbeat * 2:
        problems.append(
            f"FAILURE_TIMEOUT_SECONDS ({failure_timeout}) should be at least twice "
            f"HEARTBEAT_INTERVAL_SECONDS ({heartbeat})"
        )

    if peers and not token:
        problems.append(
            "INTERNAL_TOKEN is empty — /internal/* endpoints would be reachable by any "
            "process on the Docker network"
        )

    if is_production(environment) and endpoint_override:
        problems.append(
            "S3_ENDPOINT_URL is set — that override exists only for local "
            "verification and would redirect real uploads away from AWS"
        )

    if is_production(environment) and token_is_weak(token):
        problems.append(
            "INTERNAL_TOKEN is missing, a documented placeholder, or shorter than "
            f"{MIN_TOKEN_LENGTH} characters — generate one with 'openssl rand -hex 32'"
        )

    return problems


def load(environment: MutableMapping[str, str] | None = None) -> dict:
    """Read settings from the environment into a plain dictionary."""
    env = os.environ if environment is None else environment
    return {
        "ENVIRONMENT": (env.get("ENVIRONMENT") or "development").strip().lower(),
        "NODE_ID": env.get("NODE_ID") or "1",
        "NODE_PRIORITY": as_int(env.get("NODE_PRIORITY"), 10),
        "NODE_PORT": as_int(env.get("NODE_PORT"), 5000),
        "PEERS": parse_peers(env.get("PEERS") or ""),
        "PEER_PRIORITIES": parse_peer_priorities(env.get("PEER_PRIORITIES") or ""),
        "S3_BUCKET": env.get("S3_BUCKET") or "",
        "S3_REGION": env.get("AWS_REGION") or "us-east-1",
        "S3_ENDPOINT_URL": (env.get("S3_ENDPOINT_URL") or "").strip(),
        "DOC_PREFIX": env.get("S3_DOC_PREFIX") or "documents/",
        "META_PREFIX": env.get("S3_META_PREFIX") or "meta/",
        "HEARTBEAT_INTERVAL": as_int(env.get("HEARTBEAT_INTERVAL_SECONDS"), 2),
        "FAILURE_TIMEOUT": as_int(env.get("FAILURE_TIMEOUT_SECONDS"), 6),
        "ELECTION_TIMEOUT": as_int(env.get("ELECTION_TIMEOUT_SECONDS"), 8),
        "INTERNAL_TOKEN": (env.get("INTERNAL_TOKEN") or "").strip(),
        "ADMIN_TOKEN": (env.get("ADMIN_TOKEN") or "").strip(),
        "MAX_UPLOAD_MB": as_int(env.get("MAX_UPLOAD_MB"), 25),
    }