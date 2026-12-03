# CloudArchive — API Reference

Base URL: `http://<host>:8000` (node 1) or `:8001` (node 2), or `http://<host>/`
behind Nginx. Every response is JSON unless stated otherwise.

Every response carries:

| Header | Meaning |
|---|---|
| `X-Served-By` | `1` or `2` — the node that handled the request |
| `X-Node-Priority` | That node's Bully priority |

**Status codes used across the API**

| Code | Meaning |
|---|---|
| 200 | Success |
| 201 | Created and verified in S3 |
| 400 | Invalid input |
| 403 | Storage permission denied (operator action required) |
| 404 | Unknown document or endpoint |
| 405 | Wrong HTTP method |
| 413 | Payload too large |
| 415 | Unsupported file type |
| 503 | Storage unavailable or verification failed |

---

## POST /upload — official assessment contract

This is the route named in requirement 1 of the assignment, so it follows the
graduated contract exactly: **200 on success, 400 on any client error**. It runs
the same validation and the same "verify in S3 before reporting success" pipeline
as `/api/upload`; only the response shape and status codes differ.

**Form fields:** identical to `/api/upload` (see below).

**200 response**

```json
{
  "success": true,
  "message": "File uploaded successfully",
  "file_id": "doc_9f3c1a77b204",
  "filename": "quarterly-report.pdf",
  "size_bytes": 284133,
  "url": "https://<bucket>.s3.<region>.amazonaws.com/documents/doc_9f3c1a77b204/quarterly-report.pdf?X-Amz-...",
  "url_available": true,
  "url_expires_in": 3600,
  "s3_key": "documents/doc_9f3c1a77b204/quarterly-report.pdf",
  "bucket": "cloudarchive-documents",
  "uploaded_at": "2026-12-02T10:31:07Z"
}
```

`url` is a short-lived presigned GET link. If presigning itself fails the file
is still stored, so the response stays 200 with `url: null` and
`url_available: false` — an error here would push the user into uploading twice.

**400 response**

```json
{
  "success": false,
  "error": "Unsupported file type: .exe",
  "code": "unsupported_file_type"
}
```

| `code` | Cause |
|---|---|
| `missing_file` | No `file` part in the multipart body |
| `invalid_request` | Not multipart, or the part has no filename |
| `unsupported_file_type` | Extension outside the allow-list |
| `file_too_large` | Body exceeded `MAX_UPLOAD_MB` (25 MB) |
| `empty_file` | Zero bytes |

A body over the limit is rejected by Flask before the view runs; the 413 handler
maps it to 400 with `code: file_too_large` **for this path only**, while
`/api/upload` keeps returning a true 413.

---

## POST /api/upload

Application-facing variant of the same pipeline. Same validation, same
verification; richer metadata, `201 Created` on success and the granular
413/415 status codes. The document is reported as created only after the
stored object's byte count has been read back from S3 and matched.

**Form fields**

| Field | Required | Rules |
|---|---|---|
| `file` | yes | Extension in the allow-list; 1 byte … `MAX_UPLOAD_MB` (25 MB) |
| `name` | no | ≤ 120 chars; defaults to the filename |
| `description` | no | ≤ 500 chars |
| `category` | no | `Reports`, `Contracts`, `Invoices`, `Research`, `Other` (default `Other`) |

Allowed extensions: `.pdf .doc .docx .xls .xlsx .ppt .pptx .txt .csv .json .md .rtf .png .jpg .jpeg .webp .zip`

**201 response**

```json
{
  "success": true,
  "message": "Document uploaded successfully",
  "document": {
    "id": "doc_9f3c1a77b204",
    "filename": "quarterly-report.pdf",
    "name": "Quarterly Financial Report",
    "description": "Budget and forecast",
    "category": "Reports",
    "extension": ".pdf",
    "size_bytes": 284133,
    "uploaded_at": "2026-12-02T10:31:07Z",
    "storage": "AWS S3",
    "bucket": "cloudarchive-it332-xxxx",
    "object_key": "documents/doc_9f3c1a77b204/quarterly-report.pdf",
    "etag": "9b2cf5a1e0…",
    "encryption": "AES256",
    "uploaded_by_node": "1",
    "url": "https://…X-Amz-Signature=…",
    "url_available": true,
    "served_by": "1"
  },
  "verification": "head_object metadata matched the uploaded byte count",
  "elapsed_ms": 812
}
```

If the document is stored but the link cannot be minted, the response is still
**201** with `"url": null`, `"url_available": false` and a `warning` field. The
document exists; returning an error would cause a duplicate upload.

**Failures**

| Code | `error` | Cause |
|---|---|---|
| 400 | `missing_file` | No `file` part |
| 400 | `validation_failed` | Empty file, bad name, unknown category, bad id |
| 413 | `validation_failed` / `payload_too_large` | Over the size limit |
| 415 | `validation_failed` | Extension not allowed |
| 500 | `verification_failed` | The object vanished between upload and head |
| 503 | `storage_unavailable` | S3 unreachable, credentials missing, or size mismatch |

`reason` accompanies `storage_unavailable` with one of
`connectivity`, `no_credentials`, `bucket_missing`, `access_denied`, `unknown`.

---

## GET /api/documents

| Query | Meaning |
|---|---|
| `q` | Case-insensitive substring over name, filename, description, category |
| `category` | Exact category match |
| `from` / `to` | Inclusive `YYYY-MM-DD` bounds on `uploaded_at` |

```json
{
  "success": true,
  "count": 2,
  "documents": [
    {
      "id": "doc_9f3c1a77b204",
      "name": "Quarterly Financial Report",
      "filename": "quarterly-report.pdf",
      "description": "Budget and forecast",
      "category": "Reports",
      "extension": ".pdf",
      "size_bytes": 284133,
      "uploaded_at": "2026-12-02T10:31:07Z",
      "storage": "AWS S3"
    }
  ],
  "filters": {"search": "", "category": "Reports", "from": "", "to": ""}
}
```

Results are sorted newest first. `403` on permission denial, `503` on
connectivity failure.

---

## GET /api/documents/{id}

Full record plus both link kinds and the display location.

```json
{
  "success": true,
  "document": {
    "id": "doc_9f3c1a77b204",
    "name": "Quarterly Financial Report",
    "object_key": "documents/doc_9f3c1a77b204/quarterly-report.pdf",
    "storage_location": "s3://cloudarchive-it332-xxxx/documents/doc_9f3c1a77b204/quarterly-report.pdf",
    "url": "https://…",
    "url_available": true,
    "download_url": "https://…&response-content-disposition=attachment…",
    "download_url_available": true
  }
}
```

`400 invalid_id` for a malformed id, `404 document_not_found` for a missing one.

---

## GET /api/documents/{id}/link

| Query | Values | Default |
|---|---|---|
| `disposition` | `inline`, `attachment` | `inline` |

```json
{
  "success": true,
  "id": "doc_9f3c1a77b204",
  "url": "https://…",
  "expires_in_seconds": 900,
  "disposition": "inline"
}
```

Nothing is cached: every call mints a new URL with a 15-minute lifetime.
`503 link_unavailable` when the document exists but the URL cannot be signed.

---

## DELETE /api/documents/{id}

Metadata is removed first, then the object.

```json
{"success": true, "message": "Document deleted", "id": "doc_9f3c1a77b204", "object_removed": true}
```

If the object delete fails, `object_removed` is `false` and a `warning` is added;
the document is already gone from the archive, so the response is still 200.

---

## GET /api/stats

```json
{
  "success": true,
  "summary": {
    "total_documents": 12,
    "uploaded_today": 3,
    "total_bytes": 4821093,
    "categories": {"Reports": 5, "Contracts": 3, "Invoices": 2, "Research": 1, "Other": 1}
  },
  "activity": [
    {"kind": "upload", "label": "Quarterly Financial Report", "node": "1", "at": "2026-12-02T10:31:07Z"}
  ]
}
```

`activity` is a cosmetic in-process feed capped at 25 entries; it is not the
source of truth and is empty after a restart. Counts always come from S3.

---

## GET /api/health

Liveness only — never touches S3, so a storage outage does not restart containers.

```json
{"status": "ok", "node_id": "1", "role": "follower", "leader_id": "2", "election_state": "stable"}
```

---

## GET /api/ready

Readiness including a real `head_bucket` probe. `200` when connected, `503` when
not, with the classified reason.

```json
{
  "status": "ready",
  "node_id": "1",
  "storage": {"connected": true, "bucket": "cloudarchive-…", "reason": null, "credential_source": "instance-role"}
}
```

`credential_source` is `instance-role` when the STS ARN contains
`:assumed-role/`, `provider-chain` otherwise, `unknown` if STS cannot be reached.

---

## GET /api/node/status

This node's view of itself. Used by peers for liveness confirmation.

```json
{
  "node_id": "1",
  "priority": 10,
  "role": "leader",
  "leader_id": "1",
  "term": 6,
  "election_state": "stable",
  "heartbeat_age_seconds": 0.412,
  "is_leader": true,
  "peers": {"http://node2:5000": {"priority": 20, "alive": true, "last_seen": 1796243391.2}},
  "counters": {"requests_handled": 84, "uploads_handled": 7, "uptime_seconds": 612}
}
```

---

## GET /api/cluster/status

Both nodes, each peer probed live. `reachable: false` means the peer did not
answer just now, which is different from "the cache thought it was down".

```json
{
  "observer": "1",
  "leader_id": "2",
  "leader_priority": 20,
  "leader_reachable": true,
  "term": 7,
  "election_state": "stable",
  "heartbeat_interval_seconds": 2,
  "failure_timeout_seconds": 6,
  "election_timeout_seconds": 8,
  "active_nodes": 2,
  "total_nodes": 2,
  "availability_percent": 100.0,
  "watchdog_running": true,
  "nodes": [
    {"node_id": "1", "priority": 10, "role": "follower", "is_local": true, "reachable": true, "term": 7},
    {"node_id": "2", "priority": 20, "role": "leader", "is_local": false, "reachable": true, "term": 7}
  ],
  "messages": []
}
```

---

## GET /api/leader

```json
{"leader_id": "2", "leader_priority": 20, "term": 7, "is_local_node": false, "election_state": "stable", "node_id": "1", "priority": 10}
```

---

## GET /api/monitoring

One round trip for the monitoring page: cluster, storage, archive summary,
activity and timestamp. Always answers `200` even during a storage outage, so the
operator can see the failure.

```json
{
  "success": true,
  "status": "healthy",
  "cluster": { "...": "as /api/cluster/status" },
  "storage": {"connected": true, "bucket": "…", "reason": null, "credential_source": "instance-role"},
  "summary": {"total_documents": 12, "uploaded_today": 3, "total_bytes": 4821093, "categories": {}},
  "activity": [],
  "watched_at": 1796243391.44
}
```

`status` is `healthy`, `partial` (a node is unreachable) or `degraded` (storage
unreachable).

---

## POST /api/election/start

Runs a real Bully contest on the calling node.

`200` — converged:

```json
{"success": true, "status": "completed", "leader_id": "2", "term": 5, "election_state": "stable", "result": {"…": "full snapshot"}}
```

`202` — the node is still waiting for a coordinator (higher-priority peer is
escalating). `400 no_peers` in single-node mode, because the contest would be
trivial and the endpoint would be misleading.

---

## GET /api/messages?limit=20

```json
{"messages": [{"kind": "COORDINATOR", "sender": "2", "recipient": "1", "detail": "accepted", "term": 7, "at": 1796243391.2}]}
```

`kind` is one of `BOOT`, `ELECTION`, `OK`, `COORDINATOR`, `HEARTBEAT`,
`HEARTBEAT_TIMEOUT`, `ELECTION_TIMEOUT`, `LEADER_UNKNOWN`, `REJECT`, `BOOT_SYNC`,
`BOOT_TAKEOVER`. The buffer holds the last 200 frames, and when it is full a
routine `HEARTBEAT` frame is evicted before any state-change frame, so a minute of
leader heartbeats cannot push the `ELECTION` / `HEARTBEAT_TIMEOUT` /
`COORDINATOR` frames out of the log.

---

## Internal endpoints

`POST /internal/heartbeat`, `/internal/election`, `/internal/coordinator`,
`/internal/ok`.

**Not public.** Two independent controls:

1. `X-Internal-Token` must equal `INTERNAL_TOKEN` (constant-time comparison).
   A missing or wrong token returns `403`.
2. The request source must be a private address. Nginx additionally returns
   `403` for `location /internal/` before any proxying.

**Heartbeat body** `{"term": 7, "leader_id": "2", "priority": 20}` →
`{"accepted": true, "at": 1796243391.2, "term": 7}`

**Election body** `{"term": 3, "candidate": "1", "priority": 10}` →
`{"type": "OK"|"NO", "node_id": "2", "priority": 20, "term": 4}`

**Coordinator body** `{"term": 5, "leader_id": "2", "priority": 20}` →
`{"accepted": true, "term": 5}`, or `{"accepted": false, "reason": "stale_term"|"weaker_claim"}`.

---

## Admin endpoints

All three routes below are **operator actions**, not public API. They require the
operator token, sent as the `X-Admin-Token` header (or as an `admin_token` form
field on a `POST`). A missing or wrong token returns `403` with
`{"success": false, "error": "forbidden"}` and performs no work.

The operator token is `ADMIN_TOKEN`, which falls back to `INTERNAL_TOKEN` when
unset. Keeping them separable matters: a container that may send coordination
frames must not automatically be allowed to seed the archive or force an
election. The token is compared with `hmac.compare_digest`.

Nginx additionally returns `403` for the whole `/api/admin/` prefix and for
`/api/election/start`, so the operations are also unreachable through the proxy.
That is the second layer, not the only one — a node port can be called directly.

**POST /api/admin/seed** — creates three real sample documents, but only when the
archive is empty. Returns `{"created": 3}` the first time and `{"created": 0}`
afterwards. It never overwrites user data.

**GET /api/admin/check/{id}** — independent proof: re-reads the object from S3 and
reports what the bucket says.

```json
{
  "success": true,
  "document_id": "doc_9f3c1a77b204",
  "bucket": "cloudarchive-…",
  "object_key": "documents/doc_9f3c1a77b204/quarterly-report.pdf",
  "size_bytes": 284133,
  "metadata_size_bytes": 284133,
  "etag": "9b2cf5a1e0…",
  "encryption": "AES256",
  "size_matches": true,
  "storage_location": "s3://…"
}
```

This is what the demo uses to prove the file is genuinely in S3 rather than in
the application's memory.

---

## Error shape

```json
{"success": false, "error": "validation_failed", "message": "Unsupported file type '.exe'. Allowed: …"}
```

Storage failures add `reason`. Messages are safe to display: they never contain
credentials, bucket policies or boto internals. The detailed cause is written to
the server log only.