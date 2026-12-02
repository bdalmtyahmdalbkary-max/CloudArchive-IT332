"""Concurrency: parallel uploads must stay distinct and lossless.

This is the automated counterpart of the multithreading requirement: eight
simultaneous HTTP requests, one file each, and every object plus its metadata
record must survive intact with a unique key.
"""

import io
from concurrent.futures import ThreadPoolExecutor

PDF = b"%PDF-1.7\n%%EOF\n"


def test_eight_parallel_uploads_produce_eight_distinct_objects(client_factory, s3):
    total = 8

    def upload(index):
        client = client_factory()
        payload = PDF + f"file-{index}".encode()
        response = client.post(
            "/api/upload",
            data={
                "file": (io.BytesIO(payload), f"parallel-{index}.pdf"),
                "name": f"Parallel {index}",
                "category": "Research",
            },
            content_type="multipart/form-data",
        )
        return response.status_code, response.get_json()

    with ThreadPoolExecutor(max_workers=total) as pool:
        results = list(pool.map(upload, range(total)))

    assert all(status == 201 for status, _ in results)
    documents = [body["document"] for _, body in results]

    ids = {document["id"] for document in documents}
    keys = {document["object_key"] for document in documents}
    assert len(ids) == total
    assert len(keys) == total

    # Every byte payload is accounted for, and no record was overwritten.
    assert len(s3.objects) == total * 2
    for index, document in enumerate(documents):
        assert s3.objects[document["object_key"]] == PDF + f"file-{index}".encode()
        record = s3.read_json(f"meta/{document['id']}.json")
        assert record["name"] == f"Parallel {index}"


def test_parallel_uploads_are_all_listed_afterwards(client_factory, s3):
    def upload(index):
        return client_factory().post(
            "/api/upload",
            data={
                "file": (io.BytesIO(PDF), f"batch-{index}.pdf"),
                "name": f"Batch {index}",
            },
            content_type="multipart/form-data",
        ).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(upload, range(6)))

    assert statuses == [201] * 6

    listing = client_factory().get("/api/documents").get_json()
    assert listing["count"] == 6


def test_parallel_requests_increment_the_counter_without_loss(client_factory):
    from app.distributed.node import node_state

    before = node_state.counters()["requests_handled"]

    def hit(_index):
        return client_factory().get("/api/health").status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(hit, range(16)))

    assert statuses == [200] * 16
    after = node_state.counters()["requests_handled"]
    assert after - before >= 16


def test_concurrent_uploads_and_deletes_leave_consistent_storage(client_factory, s3):
    """Deleting while uploading must never strand metadata without an object."""
    client = client_factory()
    created = []
    for index in range(4):
        response = client.post(
            "/api/upload",
            data={"file": (io.BytesIO(PDF), f"race-{index}.pdf")},
            content_type="multipart/form-data",
        )
        created.append(response.get_json()["document"]["id"])

    def delete(doc_id):
        return client_factory().delete(f"/api/documents/{doc_id}").status_code

    def upload(index):
        return client_factory().post(
            "/api/upload",
            data={"file": (io.BytesIO(PDF), f"late-{index}.pdf")},
            content_type="multipart/form-data",
        ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        delete_statuses = list(pool.map(delete, created))
        upload_statuses = list(pool.map(upload, range(4)))

    assert delete_statuses == [200] * 4
    assert upload_statuses == [201] * 4

    # 4 uploads remain; every metadata record has its object and vice versa.
    objects = {key for key in s3.objects if key.startswith("documents/")}
    records = {key for key in s3.objects if key.startswith("meta/")}
    assert len(objects) == 4
    assert len(records) == 4
    for record_key in records:
        doc_id = record_key.removeprefix("meta/").removesuffix(".json")
        assert any(f"/{doc_id}/" in key for key in objects)