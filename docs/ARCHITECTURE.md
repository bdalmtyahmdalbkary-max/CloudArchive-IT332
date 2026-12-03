# CloudArchive — Architecture

## 1. Deployment topology

```
                    ┌─────────────────────────────┐
   browser ────────►│  Nginx :80  (bonus profile) │
                    │  least_conn load balancer   │
                    └───────────┬─────────────────┘
                                │  /internal/ → 403
                 ┌──────────────┴──────────────┐
                 ▼                             ▼
        ┌─────────────────┐           ┌─────────────────┐
        │  node1 :5000    │◄─────────►│  node2 :5000    │
        │  priority 10    │  ELECTION │  priority 20    │
        │  1 worker       │  OK       │  1 worker       │
        │  16 threads     │  COORD.   │  16 threads     │
        └────────┬────────┘ HEARTBEAT └────────┬────────┘
                 │                             │
                 └───────────┬─────────────────┘
                             ▼
                  ┌──────────────────────┐
                  │  AWS S3 (one bucket) │
                  │  documents/<id>/<f>  │
                  │  meta/<id>.json      │
                  └──────────────────────┘
```

Both nodes are **independent containers**. They share no memory, no volume and no
local database. The only shared state is the S3 bucket, which is what makes the
pair a distributed system rather than two copies of the same program.

## 2. Why two containers are not automatically "distributed"

Running the same image twice gives you two processes. It becomes a distributed
system only when the processes (a) coordinate through a protocol, (b) survive one
another's failure, and (c) share durable state. CloudArchive satisfies all three:

| Requirement | Implementation | Where |
|---|---|---|
| Coordination protocol | Bully election over real HTTP (`ELECTION` / `OK` / `COORDINATOR`) | `app/distributed/bully.py` |
| Failure detection | Leader heartbeat every 2 s; follower timeout after 6 s | `app/distributed/heartbeat.py` |
| Automatic recovery | Survivor re-runs the election, term increments | `app/distributed/heartbeat.py` |
| Shared durable state | Documents and metadata both stored in S3 | `app/services/s3_service.py` |
| Traffic distribution | Nginx `least_conn` in front of both nodes | `nginx/nginx.conf` |

A document uploaded to node 1 is listed and downloadable from node 2 because the
metadata record lives in S3, not in the process that accepted the upload.

## 3. Process model (deliberate constraint)

Each container runs **one** Gunicorn worker with **16** threads:

```
gunicorn --workers 1 --threads 16 run:app
```

Election state (`node_id`, `term`, `leader_id`, heartbeat clock) lives in this
process's memory. Two workers inside one container would each hold a different
view and the same container would answer "who leads?" with two different answers
on consecutive requests — a cluster that only looks correct. Concurrency is
provided by threads (which also satisfies the multithreading requirement), and
redundancy by the second container.

## 4. Layer responsibilities

| Layer | Module | Responsibility |
|---|---|---|
| Configuration | `app/config.py` | Environment parsing, validation, production fail-fast |
| Routes | `app/routes/*.py` | HTTP contract, status codes, response shaping |
| Services | `app/services/*.py` | Upload verification, key layout, metadata, presigning |
| Distributed | `app/distributed/*.py` | Node state, Bully election, heartbeat, cluster view |
| Utilities | `app/utils/*.py` | Validation, logging, internal-endpoint guard |
| Presentation | `app/templates`, `app/static` | Server-rendered shell + fetch-driven UI |

Routes never touch boto3 directly; everything goes through the service layer so
the key layout and the "verify before success" rule are enforced in one place.

## 5. Upload path

1. `POST /upload` (official contract, 200/400) and `POST /api/upload`
   (application contract, 201/400/413/415) both enter the same service
   function, which validates filename, extension and measured byte size.
2. `DocumentService.create` generates `doc_<12 hex>` and uploads to
   `documents/<doc_id>/<safe name>` with AES-256 server-side encryption.
3. `head_object` re-reads the stored object and compares `ContentLength` with the
   measured size. A mismatch deletes the object and returns 503.
4. The metadata record is written to `meta/<doc_id>.json`. If that write fails,
   the object is deleted so no orphan remains.
5. Only then is success reported. A presign failure after this point is a warning
   with HTTP 201 — the document *is* stored, and returning an error would make
   the user upload it twice.

## 6. Metadata-first deletion

`DELETE /api/documents/<id>` removes the metadata record first, then the object.
If the object delete fails, the archive no longer references it, so the visible
state stays consistent and the orphan is logged for lifecycle cleanup.

## 7. Error classification

S3 failures are classified, not flattened:

| boto condition | Reason code | HTTP |
|---|---|---|
| `NoCredentialsError` / `PartialCredentialsError` | `no_credentials` | 503 |
| `EndpointConnectionError` / `ConnectTimeoutError` / 5xx | `connectivity` | 503 |
| `AccessDenied` / `403` | `access_denied` | 403 |
| `NoSuchKey` / `NoSuchBucket` / `404` | `not_found` | 404 / 503 |
| anything else | `unknown` | 503 |

A permission problem is deliberately 403 and not 503: it is the operator's to
fix, not a transient condition a client should retry.

## 8. Security boundaries

| Surface | Control |
|---|---|
| `/internal/*` (election, heartbeat) | Shared token (constant-time compare) **and** private-source check |
| Nginx | `location /internal/ { return 403; }` placed before all proxy rules |
| AWS credentials | Instance role only; no key in code, image, or compose file |
| S3 objects | Private bucket, AES-256 SSE, short-lived presigned URLs (15 min) |
| Uploaded names | `werkzeug.secure_filename` plus a strict character filter |
| Admin endpoints | Seed is idempotent; the demo check is read-only |

The token is read per call, not captured at import, so a rotated value is used
immediately.

## 9. Observability

`GET /api/monitoring` composes three independent sources in one response:

* **cluster** — this node's state plus a live `/api/node/status` probe of each
  peer (`reachable` is what the peer answered, not what the cache believed);
* **storage** — a real `head_bucket` plus the STS credential source;
* **archive** — counts and byte totals computed from S3 metadata.

Every HTTP response carries `X-Served-By` and `X-Node-Priority`, which makes load
balancing observable with `curl -I` and proves which container handled a request.

## 10. Known limitations

1. **Split-brain is bounded, not eliminated.** With exactly two nodes and no
   quorum there is a window in which both can believe they lead (for example a
   partition where the leader cannot reach the follower but the follower's
   election message also fails). Mitigations: monotonic terms (stale frames are
   rejected), leader re-assert, and `(priority, node_id)` tie-break on equal
   terms. A real fix needs a majority quorum, i.e. three or more nodes.
2. **Single-writer metadata assumption.** Two simultaneous uploads of different
   documents are safe (distinct ids). Concurrent *modification* of the same
   document is not modelled; the system has no update operation.
3. **One worker per container** by design; horizontal scale is achieved by adding
   nodes, not workers, because election state is per process.
4. **Heartbeat traffic is HTTP on a private bridge network**, not mTLS. Acceptable
   inside a single Docker network; production would terminate TLS.
5. **Presigned URLs are time-limited**; a link copied from the page expires after
   15 minutes by design.