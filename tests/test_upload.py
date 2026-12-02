"""POST /api/upload: success path, validation failures and storage failures."""

import io

import pytest

from app.services.s3_service import S3Service, StorageUnavailable

from conftest import client_error, make_config

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def upload_payload(content=PDF_BYTES, filename="report.pdf", **form):
    data = {"file": (io.BytesIO(content), filename)}
    data.update({key: value for key, value in form.items() if value is not None})
    return data


def test_upload_stores_object_and_metadata_then_returns_201(client, s3):
    response = client.post(
        "/api/upload",
        data=upload_payload(name="Q1 Report", category="Reports", description="Numbers"),
        content_type="multipart/form-data",
    )

    assert response.status_code == 201
    body = response.get_json()
    assert body["success"] is True
    document = body["document"]
    assert document["name"] == "Q1 Report"
    assert document["category"] == "Reports"
    assert document["filename"] == "report.pdf"
    assert document["size_bytes"] == len(PDF_BYTES)
    assert document["storage"] == "AWS S3"
    assert document["url_available"] is True
    assert document["object_key"].startswith("documents/doc_")

    # The bytes and the record must both really exist in the object store.
    keys = s3.keys()
    assert document["object_key"] in keys
    assert f"meta/{document['id']}.json" in keys
    assert s3.objects[document["object_key"]] == PDF_BYTES
    assert s3.read_json(f"meta/{document['id']}.json")["id"] == document["id"]


def test_upload_reports_the_serving_node_and_elapsed_time(client):
    response = client.post(
        "/api/upload",
        data=upload_payload(),
        content_type="multipart/form-data",
    )
    body = response.get_json()
    assert body["document"]["served_by"] == "node1"
    assert response.headers["X-Served-By"] == "node1"
    assert response.headers["X-Node-Priority"] == "10"
    assert isinstance(body["elapsed_ms"], int)


def test_upload_falls_back_to_the_filename_when_no_name_given(client):
    response = client.post(
        "/api/upload", data=upload_payload(), content_type="multipart/form-data"
    )
    assert response.get_json()["document"]["name"] == "report.pdf"


def test_upload_defaults_to_other_category(client):
    response = client.post(
        "/api/upload", data=upload_payload(), content_type="multipart/form-data"
    )
    assert response.get_json()["document"]["category"] == "Other"


def test_upload_without_a_file_returns_400(client):
    response = client.post("/api/upload", data={}, content_type="multipart/form-data")
    assert response.status_code == 400
    assert response.get_json()["error"] == "missing_file"


def test_upload_rejects_unsupported_extension_with_415(client, s3):
    response = client.post(
        "/api/upload",
        data=upload_payload(filename="malware.exe", content=b"MZ"),
        content_type="multipart/form-data",
    )
    assert response.status_code == 415
    assert s3.keys() == []


def test_upload_rejects_empty_file_with_400(client):
    response = client.post(
        "/api/upload",
        data=upload_payload(content=b"", filename="empty.txt"),
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "empty" in response.get_json()["message"].lower()


def test_upload_rejects_unknown_category_with_400(client, s3):
    response = client.post(
        "/api/upload",
        data=upload_payload(category="Classified"),
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert s3.keys() == []


def test_upload_returns_503_when_storage_rejects_the_write(client, s3):
    s3.fail_upload = client_error("AccessDenied", 403, "PutObject")

    response = client.post(
        "/api/upload", data=upload_payload(), content_type="multipart/form-data"
    )

    assert response.status_code == 503
    body = response.get_json()
    assert body["error"] == "storage_unavailable"
    assert body["reason"] == "access_denied"
    assert s3.keys() == []


def test_upload_returns_503_when_credentials_are_missing(client, s3):
    from botocore.exceptions import NoCredentialsError

    s3.fail_upload = NoCredentialsError()

    response = client.post(
        "/api/upload", data=upload_payload(), content_type="multipart/form-data"
    )

    assert response.status_code == 503
    assert response.get_json()["reason"] == "no_credentials"
    assert "instance role" in response.get_json()["message"]


def test_size_mismatch_rolls_back_and_returns_503(client, s3, monkeypatch):
    def lying_head(self, key):
        return {"size": 999999, "etag": "x", "encryption": "AES256", "content_type": "application/pdf"}

    monkeypatch.setattr(S3Service, "head_document", lying_head)

    response = client.post(
        "/api/upload", data=upload_payload(), content_type="multipart/form-data"
    )

    assert response.status_code == 503
    # Nothing may remain: no bytes and, critically, no metadata record.
    assert s3.keys() == []


def test_metadata_failure_removes_the_orphaned_object(client, s3, monkeypatch):
    def failing_metadata(self, doc_id, record):
        raise StorageUnavailable("unknown", "metadata write rejected")

    monkeypatch.setattr(S3Service, "put_metadata", failing_metadata)

    response = client.post(
        "/api/upload", data=upload_payload(), content_type="multipart/form-data"
    )

    assert response.status_code == 503
    assert s3.keys() == []


def test_presign_failure_still_reports_success_with_a_warning(client, s3):
    """The document is stored; a link failure must never prompt a second upload."""
    s3.fail_presign = client_error("AccessDenied", 403, "GetObject")

    response = client.post(
        "/api/upload", data=upload_payload(), content_type="multipart/form-data"
    )

    assert response.status_code == 201
    body = response.get_json()
    assert body["document"]["url"] is None
    assert body["document"]["url_available"] is False
    assert "warning" in body
    assert len(s3.keys()) == 2


def test_oversized_payload_is_rejected_with_json(client, monkeypatch):
    """The 413 handler must speak JSON so the upload UI can show the real cause."""
    from app import create_app
    from app.distributed.heartbeat import heartbeat_service

    monkeypatch.setattr(heartbeat_service, "start", lambda: None)
    app = create_app(make_config(MAX_CONTENT_LENGTH=1024))
    app.config.update(TESTING=True, MAX_CONTENT_LENGTH=1024)

    response = app.test_client().post(
        "/api/upload",
        data=upload_payload(content=b"x" * 4096, filename="big.txt"),
        content_type="multipart/form-data",
    )

    assert response.status_code == 413
    assert response.get_json()["error"] == "payload_too_large"


@pytest.mark.parametrize("filename", ["notes.txt", "sheet.csv", "deck.pptx", "image.webp"])
def test_upload_accepts_every_supported_family(client, filename):
    response = client.post(
        "/api/upload",
        data=upload_payload(content=b"payload", filename=filename),
        content_type="multipart/form-data",
    )
    assert response.status_code == 201