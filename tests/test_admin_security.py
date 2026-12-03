"""Administrative endpoints must be closed without the operator token.

Three routes can change or expose system state:

* ``POST /api/admin/seed``        writes sample objects into the archive;
* ``GET  /api/admin/check/<id>``  reveals bucket/object layout for a document;
* ``POST /api/election/start``    forces a Bully contest on a healthy cluster.

All three are reachable over HTTP, so they cannot depend on Nginx alone: a node
port is published for the live demo and can be called directly. These tests pin
the behaviour of the in-app guard, independent of the proxy rules (which are
checked separately in ``test_deployment_artifacts.py``).
"""

import io

import pytest

SAMPLE = b"CloudArchive admin-protection sample\n"

ADMIN_PATHS = [
    ("post", "/api/admin/seed"),
    ("get", "/api/admin/check/doc_0123456789ab"),
    ("post", "/api/election/start"),
]


def call(client, method: str, path: str, headers=None, **kwargs):
    return getattr(client, method)(path, headers=headers or {}, **kwargs)


@pytest.mark.parametrize("method, path", ADMIN_PATHS)
def test_admin_routes_reject_requests_without_a_token(client, method, path, s3):
    response = call(client, method, path)

    assert response.status_code == 403, path
    body = response.get_json()
    assert body["error"] == "forbidden"
    # The refusal must not disclose the expected secret or the node identity.
    raw = response.get_data(as_text=True)
    assert "unit-test-internal-token" not in raw
    assert "cloudarchive-test-bucket" not in raw
    assert s3.keys() == [], "a refused admin call must not touch storage"


@pytest.mark.parametrize("method, path", ADMIN_PATHS)
def test_admin_routes_reject_a_wrong_token(client, method, path, s3):
    response = call(client, method, path, headers={"X-Admin-Token": "not-the-real-token"})

    assert response.status_code == 403
    assert response.get_json()["error"] == "forbidden"
    assert s3.keys() == []


def test_cluster_token_is_not_an_operator_token_for_seeding(s3, monkeypatch):
    """The two secrets are separate: the coordination token must not grant admin.

    This is the point of splitting them — a container that can send heartbeats
    should not automatically be able to seed the archive or force elections.
    """
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service
    from conftest import TEST_TOKEN, make_config

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)
    app = create_app(make_config(INTERNAL_TOKEN=TEST_TOKEN, ADMIN_TOKEN="operator-only-" + "x" * 24))
    client = app.test_client()

    response = client.post("/api/admin/seed", headers={"X-Internal-Token": TEST_TOKEN})
    assert response.status_code == 403

    accepted = client.post(
        "/api/admin/seed", headers={"X-Admin-Token": "operator-only-" + "x" * 24}
    )
    assert accepted.status_code == 200
    assert accepted.get_json()["created"] == 3


def test_admin_token_may_be_supplied_as_a_form_field_for_curl(client, admin_headers):
    """A live demo should not require assembling a header by hand."""
    token = admin_headers["X-Admin-Token"]

    response = client.post("/api/admin/seed", data={"admin_token": token})

    assert response.status_code == 200
    assert response.get_json()["created"] == 3


def test_admin_token_is_not_written_into_the_rendered_page(client):
    """The page must not embed the secret; the operator types it."""
    html = client.get("/monitoring").get_data(as_text=True)

    assert "X-Admin-Token" in html, "the field is labelled for the operator"
    assert "unit-test-internal-token-0123456789abcdef" not in html


def test_seeding_requires_no_token_only_when_none_is_configured(s3, monkeypatch):
    """With no token configured the route is closed, never silently open."""
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service
    from conftest import make_config

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)
    app = create_app(make_config(INTERNAL_TOKEN="", ADMIN_TOKEN=""))
    client = app.test_client()

    response = client.post("/api/admin/seed")

    assert response.status_code == 403
    assert s3.keys() == []


def test_public_document_routes_remain_open(client):
    """Hardening the admin surface must not turn the product into a locked box."""
    uploaded = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(SAMPLE), "public.txt"), "name": "Public"},
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 201

    assert client.get("/api/documents").status_code == 200
    assert client.get("/api/monitoring").status_code == 200
    assert client.get("/api/health").status_code == 200