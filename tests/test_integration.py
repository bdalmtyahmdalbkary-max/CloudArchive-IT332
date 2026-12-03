"""End-to-end flows across the HTTP surface.

These tests drive the real Flask stack (routing, validation, services, error
handlers) and only replace the S3 transport. They are the closest thing to the
graded demonstration that can run without AWS.
"""

import io

import pytest

SAMPLE = b"CloudArchive integration sample\n"


def test_full_document_lifecycle(client):
    """upload -> list -> search -> detail -> link -> delete -> gone."""
    created = client.post(
        "/api/upload",
        data={
            "file": (io.BytesIO(SAMPLE), "lifecycle.txt"),
            "name": "Lifecycle Document",
            "description": "created by the integration test",
            "category": "Research",
        },
        content_type="multipart/form-data",
    )
    assert created.status_code == 201
    document = created.get_json()["document"]
    doc_id = document["id"]

    listing = client.get("/api/documents").get_json()
    assert any(item["id"] == doc_id for item in listing["documents"])

    found = client.get("/api/documents?q=lifecycle").get_json()
    assert found["count"] == 1

    detail = client.get(f"/api/documents/{doc_id}").get_json()["document"]
    assert detail["size_bytes"] == len(SAMPLE)
    assert detail["category"] == "Research"
    assert detail["storage_location"].startswith("s3://")

    link = client.get(f"/api/documents/{doc_id}/link").get_json()
    assert link["success"] is True

    deleted = client.delete(f"/api/documents/{doc_id}")
    assert deleted.status_code == 200

    assert client.get(f"/api/documents/{doc_id}").status_code == 404
    assert client.get("/api/documents").get_json()["count"] == 0


def test_every_document_view_renders(client):
    for path in ["/", "/documents", "/monitoring"]:
        response = client.get(path)
        assert response.status_code == 200, path
        assert b"<html" in response.data.lower()


def test_detail_page_renders_for_any_wellformed_id(client):
    """The page is a shell: the id is resolved by the browser via the API."""
    response = client.get("/documents/doc_0123456789ab")
    assert response.status_code == 200


def test_unknown_page_returns_html_404(client):
    response = client.get("/does-not-exist")
    assert response.status_code == 404
    assert b"<html" in response.data.lower()


def test_unknown_api_route_returns_json_404(client):
    response = client.get("/api/does-not-exist")
    assert response.status_code == 404
    assert response.get_json()["error"] == "not_found"


def test_wrong_method_on_the_api_returns_json_405(client):
    response = client.put("/api/documents")
    assert response.status_code == 405
    assert response.get_json()["error"] == "method_not_allowed"


def test_health_endpoint_never_touches_storage(client, s3):
    s3.fail_head = RuntimeError("storage must not be probed by liveness")
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok"
    assert body["node_id"] == "node1"


def test_readiness_reflects_storage_state(client, s3):
    ready = client.get("/api/ready")
    assert ready.status_code == 200
    assert ready.get_json()["storage"]["connected"] is True

    from conftest import client_error

    s3.fail_head = client_error("AccessDenied", 403, "HeadBucket")
    degraded = client.get("/api/ready")
    assert degraded.status_code == 503
    assert degraded.get_json()["status"] == "degraded"


def test_node_status_exposes_the_election_fields(client):
    body = client.get("/api/node/status").get_json()
    for field in ("node_id", "priority", "role", "leader_id", "term", "election_state"):
        assert field in body
    assert body["node_id"] == "node1"


def test_single_node_election_endpoint_explains_it_cannot_run(client, admin_headers):
    response = client.post("/api/election/start", headers=admin_headers)
    assert response.status_code == 400
    assert response.get_json()["error"] == "no_peers"


def test_monitoring_snapshot_combines_cluster_storage_and_archive(client):
    client.post(
        "/api/upload",
        data={"file": (io.BytesIO(SAMPLE), "monitor.txt"), "name": "Monitored"},
        content_type="multipart/form-data",
    )

    body = client.get("/api/monitoring").get_json()

    assert body["success"] is True
    assert body["summary"]["total_documents"] == 1
    assert body["cluster"]["total_nodes"] == 1
    assert body["cluster"]["active_nodes"] == 1
    assert body["storage"]["connected"] is True
    assert body["status"] == "healthy"
    assert "watched_at" in body


def test_every_response_identifies_the_serving_node(client):
    for path in ["/api/health", "/api/node/status", "/api/documents"]:
        response = client.get(path)
        assert response.headers["X-Served-By"] == "node1"
        assert response.headers["X-Node-Priority"] == "10"


def test_activity_feed_records_uploads_and_deletes(client):
    created = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(SAMPLE), "activity.txt"), "name": "Activity Doc"},
        content_type="multipart/form-data",
    ).get_json()["document"]

    body = client.get("/api/stats").get_json()
    assert any(entry["kind"] == "upload" for entry in body["activity"])

    client.delete(f"/api/documents/{created['id']}")

    body = client.get("/api/stats").get_json()
    assert any(entry["kind"] == "delete" for entry in body["activity"])


def test_seed_creates_real_documents_only_once(client, s3, admin_headers):
    first = client.post("/api/admin/seed", headers=admin_headers).get_json()
    assert first["created"] == 3

    second = client.post("/api/admin/seed", headers=admin_headers).get_json()
    assert second["created"] == 0

    listing = client.get("/api/documents").get_json()
    assert listing["count"] == 3
    # Seeded documents are genuine objects, not synthetic rows.
    assert len(s3.objects) == 6


def test_independent_storage_check_proves_the_object_exists(client, admin_headers):
    created = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(SAMPLE), "proof.txt"), "name": "Proof Doc"},
        content_type="multipart/form-data",
    ).get_json()["document"]

    proof = client.get(f"/api/admin/check/{created['id']}", headers=admin_headers).get_json()

    assert proof["success"] is True
    assert proof["size_matches"] is True
    assert proof["size_bytes"] == len(SAMPLE)
    assert proof["encryption"] == "AES256"
    assert proof["bucket"] == "cloudarchive-test-bucket"


def test_independent_storage_check_reports_unknown_documents(client, admin_headers):
    response = client.get("/api/admin/check/doc_ffffffffffff", headers=admin_headers)
    assert response.status_code == 404


@pytest.mark.parametrize("path", ["/api/documents", "/api/stats", "/api/monitoring"])
def test_storage_outage_degrades_listing_endpoints_gracefully(client, s3, path):
    from conftest import client_error

    from botocore.exceptions import EndpointConnectionError

    s3.fail_list = EndpointConnectionError(endpoint_url="https://s3.amazonaws.com")
    s3.fail_head = client_error("AccessDenied", 403, "HeadBucket")

    response = client.get(path)

    if path == "/api/monitoring":
        # Monitoring must still answer so the operator can see the outage.
        assert response.status_code == 200
        assert response.get_json()["storage"]["connected"] is False
    else:
        assert response.status_code == 503
        assert response.get_json()["error"] == "storage_unavailable"