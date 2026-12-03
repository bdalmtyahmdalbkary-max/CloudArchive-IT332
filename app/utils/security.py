"""Endpoint protection for node-to-node traffic and operator routes.

Two different audiences, two different controls:

``internal_only``  guards ``/internal/*`` — the heartbeat and Bully frames
                   exchanged between containers. A shared secret plus a
                   private-source check, because these calls are machine to
                   machine.

``admin_only``     guards operator actions — seeding the archive, the
                   independent storage check, and forcing an election. These are
                   reachable from a browser, so the token is the control and it
                   is a *separate* secret from the cluster token: leaking the
                   operator credential must not let an attacker forge
                   coordination frames, and vice versa.

Neither decorator is the only layer: Nginx also refuses ``/internal/*`` and the
administrative prefix outright. The token check must hold on its own, though,
because a node port can be reached directly, bypassing the proxy.

Both read their secrets from the *current application's* configuration rather
than the base ``Config`` class, so a test or a second deployment with different
credentials is authenticated against its own values.
"""

import hmac
from functools import wraps
from ipaddress import ip_address

from flask import current_app, jsonify, request

ADMIN_HEADER = "X-Admin-Token"


def _is_private(remote_addr: str | None) -> bool:
    if not remote_addr:
        return False
    try:
        address = ip_address(remote_addr)
        return address.is_private or str(address) == "::1"
    except ValueError:
        return False


def _forbidden(detail: str, message: str):
    # Stable body: the caller learns the route exists but is closed, and no
    # internal detail (expected value, node identity) is echoed back.
    return jsonify({"success": False, "error": "forbidden", "detail": detail, "message": message}), 403


def internal_only(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        expected = current_app.config.get("INTERNAL_TOKEN", "")
        if expected:
            supplied = request.headers.get("X-Internal-Token", "")
            if not hmac.compare_digest(supplied, expected):
                return _forbidden("invalid internal token", "Internal endpoint.")

        if not _is_private(request.remote_addr):
            return _forbidden("internal endpoints are not public", "Internal endpoint.")

        return view(*args, **kwargs)

    return wrapper


def admin_only(view):
    """Require the operator token on administrative endpoints.

    The token may arrive in the ``X-Admin-Token`` header (used by the monitoring
    page and scripts) or, for a plain ``curl -d`` demo, in a form field. A
    deployment with no configured token has no operator credential at all, so the
    route is closed rather than open.
    """

    @wraps(view)
    def wrapper(*args, **kwargs):
        expected = (
            current_app.config.get("ADMIN_TOKEN")
            or current_app.config.get("INTERNAL_TOKEN")
            or ""
        )
        if not expected:
            return _forbidden("no operator token is configured", "This endpoint requires an operator token.")

        supplied = request.headers.get(ADMIN_HEADER, "")
        if not supplied and request.method == "POST":
            supplied = request.form.get("admin_token", "")
        if not hmac.compare_digest(supplied, expected):
            return _forbidden("invalid operator token", "This endpoint requires an operator token.")

        return view(*args, **kwargs)

    return wrapper