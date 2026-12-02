"""Internal-endpoint protection.

Node-to-node routes must not be callable from the public internet. Two layers: a
shared token header (constant-time comparison) and a private-source check.
Requests proxied by Nginx arrive from the proxy's private address, so the token
remains the authoritative control — and Nginx additionally refuses ``/internal/``
outright.
"""

import hmac
from functools import wraps
from ipaddress import ip_address

from flask import jsonify, request

from app.config import Config


def _is_private(remote_addr: str | None) -> bool:
    if not remote_addr:
        return False
    try:
        address = ip_address(remote_addr)
        return address.is_private or str(address) == "::1"
    except ValueError:
        return False


def internal_only(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if Config.INTERNAL_TOKEN:
            supplied = request.headers.get("X-Internal-Token", "")
            if not hmac.compare_digest(supplied, Config.INTERNAL_TOKEN):
                return jsonify({"error": "forbidden", "detail": "invalid internal token"}), 403

        if not _is_private(request.remote_addr):
            return jsonify({"error": "forbidden", "detail": "internal endpoints are not public"}), 403

        return view(*args, **kwargs)

    return wrapper