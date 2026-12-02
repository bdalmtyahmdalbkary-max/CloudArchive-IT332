"""S3 key layout, metadata round-trips and failure classification."""

import io

import pytest
from botocore.exceptions import EndpointConnectionError, NoCredentialsError

from app.services.s3_service import (
    REASON_ACCESS_DENIED,
    REASON_CONNECTIVITY,
    REASON_CREDENTIALS,
    REASON_NOT_FOUND,
    DocumentNotFound,
    S3Service,
    StorageUnavailable,
    classify,
    new_document_id,
    utc_now_iso,
)

from conftest import client_error


def test_key_layout_separates_bytes_from_metadata():
    assert S3Service.document_key("doc_0123456789ab", "report.pdf") == (
        "documents/doc_0123456789ab/report.pdf"
    )
    assert S3Service.meta_key("doc_0123456789ab") == "meta/doc_0123456789ab.json"


def test_new_document_id_matches_expected_shape():
    doc_id = new_document_id()
    assert doc_id.startswith("doc_")
    assert len(doc_id) == 16
    assert doc_id != new_document_id()


def test_utc_now_iso_is_second_precision_zulu():
    stamp = utc_now_iso()
    assert stamp.endswith("Z")
    assert len(stamp) == 20


def test_put_and_head_round_trip_proves_the_byte_count(s3):
    service = S3Service()
    payload = b"hello cloudarchive"
    key = service.document_key("doc_0123456789ab", "note.txt")

    service.put_document(io.BytesIO(payload), key, "text/plain")
    proof = service.head_document(key)

    assert proof["size"] == len(payload)
    assert proof["encryption"] == "AES256"
    assert proof["content_type"] == "text/plain"


def test_head_of_missing_object_raises_document_not_found(s3):
    service = S3Service()
    with pytest.raises(DocumentNotFound):
        service.head_document("documents/doc_ffffffffffff/missing.txt")


def test_metadata_round_trip(s3):
    service = S3Service()
    record = {"id": "doc_0123456789ab", "name": "Q1 Report", "size_bytes": 12}

    service.put_metadata("doc_0123456789ab", record)
    assert service.get_metadata("doc_0123456789ab") == record


def test_missing_metadata_raises_document_not_found(s3):
    with pytest.raises(DocumentNotFound):
        S3Service().get_metadata("doc_ffffffffffff")


def test_list_metadata_reads_every_json_record_and_skips_other_objects(s3):
    service = S3Service()
    service.put_metadata("doc_000000000001", {"id": "doc_000000000001"})
    service.put_metadata("doc_000000000002", {"id": "doc_000000000002"})
    s3.seed_json("meta/not-json.txt", {"ignored": True})

    records = service.list_metadata()
    assert {record["id"] for record in records} == {"doc_000000000001", "doc_000000000002"}


def test_delete_metadata_removes_the_record(s3):
    service = S3Service()
    service.put_metadata("doc_000000000003", {"id": "doc_000000000003"})
    service.delete_metadata("doc_000000000003")

    with pytest.raises(DocumentNotFound):
        service.get_metadata("doc_000000000003")


def test_presigned_url_sets_download_disposition_only_when_asked(s3):
    service = S3Service()
    inline = service.presigned_url("documents/doc_0123456789ab/report.pdf")
    attachment = service.presigned_url(
        "documents/doc_0123456789ab/report.pdf", filename="report.pdf"
    )

    assert "response-content-disposition=" in inline
    assert "attachment" not in inline
    assert 'attachment; filename="report.pdf"' in attachment


def test_health_reports_instance_role_credentials(s3):
    health = S3Service().health()
    assert health["connected"] is True
    assert health["bucket"] == "cloudarchive-test-bucket"
    assert health["credential_source"] == "instance-role"


def test_health_reports_failure_against_an_unavailable_backend(s3):
    s3.fail_head = client_error("AccessDenied", 403, "HeadBucket")
    health = S3Service().health()
    assert health["connected"] is False
    assert health["reason"] == REASON_ACCESS_DENIED


def test_upload_failure_becomes_storage_unavailable(s3):
    s3.fail_upload = client_error("AccessDenied", 403, "PutObject")
    with pytest.raises(StorageUnavailable) as error:
        S3Service().put_document(io.BytesIO(b"x"), "documents/doc_0123456789ab/x.txt", "text/plain")
    assert error.value.reason == REASON_ACCESS_DENIED


def test_presign_failure_is_classified(s3):
    s3.fail_presign = client_error("AccessDenied", 403, "GetObject")
    with pytest.raises(StorageUnavailable) as error:
        S3Service().presigned_url("documents/doc_0123456789ab/x.txt")
    assert error.value.reason == REASON_ACCESS_DENIED


@pytest.mark.parametrize(
    "error, expected",
    [
        (NoCredentialsError(), REASON_CREDENTIALS),
        (EndpointConnectionError(endpoint_url="https://s3.amazonaws.com"), REASON_CONNECTIVITY),
        (client_error("AccessDenied", 403), REASON_ACCESS_DENIED),
        (client_error("NoSuchBucket", 404), REASON_NOT_FOUND),
        (client_error("NoSuchKey", 404), REASON_NOT_FOUND),
        (client_error("SlowDown", 503), REASON_CONNECTIVITY),
        (client_error("SomethingOdd", 400), "unknown"),
        (RuntimeError("boom"), "unknown"),
    ],
)
def test_classify_maps_each_failure_to_a_stable_reason(error, expected):
    assert classify(error) == expected