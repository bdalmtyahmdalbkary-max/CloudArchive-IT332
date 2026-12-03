"""The official ``POST /upload`` endpoint required by the assignment.

The contract differs from ``/api/upload`` in exactly two places, and both are
asserted here:

* success is **200**, not 201;
* every rejected request is **400**, with a precise ``code`` in the body.

Everything else must behave identically: the same validation, the same S3 keys,
the same metadata record. These tests also prove that a failure never leaves a
half-written document behind.
"""

import io
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.s3_service import S3Service
from conftest import client_error, make_config

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def upload_payload(content=PDF_BYTES, filename="report.pdf", **form):
    data = {"file": (io.BytesIO(content), filename)}
    data.update({key: value for key, value in form.items() if value is not None})
    return data


def post(client, path="/upload", **kwargs):
    return client.post(path, data=upload_payload(**kwargs), content_type="multipart/form-data")


# --- success contract -----------------------------------------------------


def test_official_upload_returns_200_and_a_link(client, s3):
    response = post(client, name="Q1 Report", category="Reports")

    assert response.status_code == 200
    body = response.get_json()
    assert body["success"] is True
    assert body["message"] == "Document uploaded successfully"

    # The requirement is explicit: the upload response carries the file link.
    assert body["url"], "the response must contain the document URL"
    assert body["url"].startswith("https://")
    assert body["url_available"] is True
    assert body["url"] == body["document"]["url"]
    assert response.headers["X-Served-By"] == "node1"


def test_official_upload_really_stores_bytes_and_metadata(client, s3):
    body = post(client).get_json()
    document = body["document"]

    assert s3.objects[document["object_key"]] == PDF_BYTES
    record = s3.read_json(f"meta/{document['id']}.json")
    assert record["size_bytes"] == len(PDF_BYTES)
    assert record["bucket"] == "cloudarchive-test-bucket"
    assert body["verification"].startswith("head_object")


def test_official_upload_is_readable_through_the_documents_api(client):
    body = post(client, name="Shared").get_json()
    listing = client.get("/api/documents").get_json()
    assert [item["id"] for item in listing["documents"]] == [body["document"]["id"]]


# --- rejection contract: always 400 on /upload ----------------------------


def test_missing_file_is_400_with_code(client):
    response = client.post("/upload", data={}, content_type="multipart/form-data")
    assert response.status_code == 400
    assert response.get_json()["code"] == "missing_file"


def test_unsupported_extension_is_400_not_415(client, s3):
    response = post(client, filename="malware.exe", content=b"MZ")
    assert response.status_code == 400
    assert response.get_json()["code"] == "unsupported_file_type"
    assert s3.keys() == [], "a rejected upload must not touch storage"


def test_empty_file_is_400(client, s3):
    response = post(client, content=b"", filename="empty.txt")
    assert response.status_code == 400
    assert response.get_json()["code"] == "invalid_request"
    assert s3.keys() == []


def test_unknown_category_is_400(client, s3):
    response = post(client, category="Classified")
    assert response.status_code == 400
    assert s3.keys() == []


def test_oversized_file_is_400_on_the_official_route(s3, monkeypatch):
    """Flask raises 413 before the view; /upload must still answer 400."""
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)
    app = create_app(make_config(MAX_CONTENT_LENGTH=64))
    client = app.test_client()

    response = client.post(
        "/upload",
        data={"file": (io.BytesIO(b"x" * 512), "big.txt")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.get_json()["code"] == "file_too_large"


def test_oversized_file_still_returns_413_on_the_ui_route(s3, monkeypatch):
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)
    app = create_app(make_config(MAX_CONTENT_LENGTH=64))
    client = app.test_client()

    response = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"x" * 512), "big.txt")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 413


# --- AWS failures ---------------------------------------------------------


def test_storage_failure_is_reported_with_a_reason(client, s3):
    s3.fail_upload = client_error("AccessDenied", 403, "PutObject")

    response = post(client)

    assert response.status_code == 503
    body = response.get_json()
    assert body["error"] == "storage_unavailable"
    assert body["reason"] == "access_denied"
    assert "IAM" in body["message"]


def test_connectivity_failure_is_reported_as_retryable(client, s3):
    s3.fail_upload = client_error("SlowDown", 503, "PutObject")

    response = post(client)
    assert response.status_code == 503
    assert response.get_json()["reason"] == "connectivity"


def test_failed_upload_leaves_no_metadata_behind(client, s3):
    s3.fail_upload = client_error("AccessDenied", 403, "PutObject")
    post(client)
    assert s3.keys() == []


# --- both routes are the same service -------------------------------------


def test_both_routes_write_the_same_object_layout(client, s3):
    official = post(client, filename="one.pdf").get_json()["document"]
    legacy = post(client, path="/api/upload", filename="two.pdf").get_json()["document"]

    assert official["object_key"].startswith("documents/doc_")
    assert legacy["object_key"].startswith("documents/doc_")
    assert official["id"] != legacy["id"]
    for document in (official, legacy):
        assert f"meta/{document['id']}.json" in s3.keys()


def test_concurrent_official_uploads_all_succeed(client_factory, s3):
    def upload(index):
        response = client_factory().post(
            "/upload",
            data={"file": (io.BytesIO(PDF_BYTES), f"parallel-{index}.pdf")},
            content_type="multipart/form-data",
        )
        return response.status_code, response.get_json()

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(upload, range(6)))

    assert [status for status, _ in results] == [200] * 6
    ids = {body["document"]["id"] for _, body in results}
    assert len(ids) == 6, "each concurrent upload must get its own document id"
    # Every stored object still matches its own byte count.
    for _, body in results:
        document = body["document"]
        assert s3.objects[document["object_key"]] == PDF_BYTES


def test_upload_counters_do_not_double_count(client):
    from app.distributed.node import node_state

    before = node_state.counters()
    post(client)
    after = node_state.counters()

    assert after["uploads_handled"] - before["uploads_handled"] == 1
    assert after["requests_handled"] - before["requests_handled"] == 1


@pytest.mark.parametrize("filename", ["../../etc/passwd.pdf", "..\\..\\win.pdf", "a b c.pdf"])
def test_path_traversal_names_are_neutralised(client, s3, filename):
    body = post(client, filename=filename).get_json()
    stored = body["document"]["filename"]

    assert "/" not in stored and "\\" not in stored
    assert ".." not in stored
    assert S3Service.document_key(body["document"]["id"], stored) == body["document"]["object_key"]