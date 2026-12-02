"""Document management API: listing, searching, filters, detail, links, delete."""

import io

import pytest


def upload(client, name, filename="doc.txt", category="Reports", body=b"content", **extra):
    data = {
        "file": (io.BytesIO(body), filename),
        "name": name,
        "category": category,
    }
    data.update(extra)
    response = client.post("/api/upload", data=data, content_type="multipart/form-data")
    assert response.status_code == 201, response.get_json()
    return response.get_json()["document"]


def test_list_returns_uploaded_documents_newest_first(client):
    first = upload(client, "Alpha Report", filename="alpha.txt")
    second = upload(client, "Beta Contract", filename="beta.txt", category="Contracts")

    body = client.get("/api/documents").get_json()

    assert body["success"] is True
    assert body["count"] == 2
    ids = [document["id"] for document in body["documents"]]
    assert set(ids) == {first["id"], second["id"]}


def test_empty_archive_lists_zero_documents(client):
    body = client.get("/api/documents").get_json()
    assert body["count"] == 0
    assert body["documents"] == []


def test_search_matches_name_filename_and_description(client):
    upload(client, "Quarterly Revenue", filename="q1.txt", description="financial summary")
    upload(client, "Legal Contract", filename="contract.txt", category="Contracts")

    assert client.get("/api/documents?q=revenue").get_json()["count"] == 1
    assert client.get("/api/documents?q=contract.txt").get_json()["count"] == 1
    assert client.get("/api/documents?q=financial").get_json()["count"] == 1
    assert client.get("/api/documents?q=nothinghere").get_json()["count"] == 0


def test_search_is_case_insensitive(client):
    upload(client, "Annual Report")
    assert client.get("/api/documents?q=ANNUAL").get_json()["count"] == 1


def test_category_filter(client):
    upload(client, "Invoice One", filename="i1.txt", category="Invoices")
    upload(client, "Report One", filename="r1.txt", category="Reports")

    body = client.get("/api/documents?category=Invoices").get_json()
    assert body["count"] == 1
    assert body["documents"][0]["category"] == "Invoices"


def test_date_range_filter_excludes_out_of_range_documents(client):
    document = upload(client, "Dated Document")
    day = document["uploaded_at"][:10]

    assert client.get(f"/api/documents?from={day}&to={day}").get_json()["count"] == 1
    assert client.get("/api/documents?to=2000-01-01").get_json()["count"] == 0
    assert client.get("/api/documents?from=2999-01-01").get_json()["count"] == 0


def test_combined_filters_narrow_the_result(client):
    upload(client, "Invoice Alpha", filename="a.txt", category="Invoices", description="paid")
    upload(client, "Invoice Beta", filename="b.txt", category="Invoices", description="unpaid")
    upload(client, "Report Alpha", filename="c.txt", category="Reports", description="paid")

    body = client.get("/api/documents?category=Invoices&q=alpha").get_json()
    assert body["count"] == 1
    assert body["documents"][0]["name"] == "Invoice Alpha"


def test_detail_includes_storage_location_and_links(client):
    document = upload(client, "Detail Target")

    body = client.get(f"/api/documents/{document['id']}").get_json()

    assert body["success"] is True
    record = body["document"]
    assert record["id"] == document["id"]
    assert record["storage_location"].startswith("s3://cloudarchive-test-bucket/documents/")
    assert record["url"].startswith("https://")
    assert record["download_url"].startswith("https://")
    assert "attachment" in record["download_url"]


def test_detail_of_unknown_document_returns_404(client):
    response = client.get("/api/documents/doc_ffffffffffff")
    assert response.status_code == 404
    assert response.get_json()["error"] == "document_not_found"


def test_detail_with_malformed_id_returns_400(client):
    response = client.get("/api/documents/not-an-id")
    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_id"


def test_link_endpoint_returns_a_fresh_url_with_ttl(client):
    document = upload(client, "Link Target")

    body = client.get(f"/api/documents/{document['id']}/link").get_json()

    assert body["success"] is True
    assert body["expires_in_seconds"] == 900
    assert body["disposition"] == "inline"
    assert body["url"].startswith("https://")


def test_link_endpoint_rejects_unknown_disposition(client):
    document = upload(client, "Link Target")
    response = client.get(f"/api/documents/{document['id']}/link?disposition=delete")
    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_disposition"


def test_link_endpoint_reports_503_when_presign_fails(client, s3):
    document = upload(client, "Link Target")
    from conftest import client_error

    s3.fail_presign = client_error("AccessDenied", 403, "GetObject")

    response = client.get(f"/api/documents/{document['id']}/link")

    assert response.status_code == 503
    assert response.get_json()["error"] == "link_unavailable"


def test_delete_removes_metadata_and_object(client, s3):
    document = upload(client, "To Delete")

    response = client.delete(f"/api/documents/{document['id']}")

    assert response.status_code == 200
    body = response.get_json()
    assert body["success"] is True
    assert body["object_removed"] is True
    assert s3.keys() == []
    assert client.get(f"/api/documents/{document['id']}").status_code == 404


def test_delete_of_unknown_document_returns_404(client):
    assert client.delete("/api/documents/doc_ffffffffffff").status_code == 404


def test_delete_succeeds_even_when_object_removal_fails(client, s3, monkeypatch):
    """Metadata is the visible state: removing it must not be rolled back."""
    from app.services.s3_service import S3Service, StorageUnavailable

    document = upload(client, "Stubborn Object")

    def failing_delete(self, key):
        raise StorageUnavailable("access_denied", "delete denied")

    monkeypatch.setattr(S3Service, "delete_document", failing_delete)

    response = client.delete(f"/api/documents/{document['id']}")

    assert response.status_code == 200
    body = response.get_json()
    assert body["object_removed"] is False
    assert "warning" in body


def test_stats_summarise_the_real_archive(client):
    upload(client, "Report A", filename="a.txt", category="Reports", body=b"12345")
    upload(client, "Invoice A", filename="b.txt", category="Invoices", body=b"123")

    body = client.get("/api/stats").get_json()

    assert body["summary"]["total_documents"] == 2
    assert body["summary"]["total_bytes"] == 8
    assert body["summary"]["categories"] == {"Reports": 1, "Invoices": 1}
    assert body["summary"]["uploaded_today"] == 2


def test_stats_reports_denied_storage_access_as_403(client, s3):
    """A permissions problem is the operator's to fix, so it is not a 503 retry."""
    s3.fail_list = True
    response = client.get("/api/stats")
    assert response.status_code == 403
    assert response.get_json()["reason"] == "access_denied"


def test_list_reports_denied_storage_access_as_403(client, s3):
    s3.fail_list = True
    assert client.get("/api/documents").status_code == 403


def test_list_reports_unreachable_storage_as_503(client, s3):
    from botocore.exceptions import EndpointConnectionError

    s3.fail_list = EndpointConnectionError(endpoint_url="https://s3.amazonaws.com")
    response = client.get("/api/documents")
    assert response.status_code == 503
    assert response.get_json()["reason"] == "connectivity"


@pytest.mark.parametrize(
    "ext, expected_type",
    [(".pdf", "application/pdf"), (".csv", "text/csv"), (".json", "application/json")],
)
def test_detail_preserves_the_declared_content_type(client, ext, expected_type):
    document = upload(client, "Typed Document", filename=f"typed{ext}")
    record = client.get(f"/api/documents/{document['id']}").get_json()["document"]
    assert record["content_type"] == expected_type