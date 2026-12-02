# CloudArchive

**Distributed Cloud Document Management & Archiving System**
IT332 — Distributed Systems & Cloud Computing

Two independent application nodes store documents in AWS S3, elect a coordinator
with a real HTTP Bully algorithm, detect a dead leader with heartbeats, and fail
over automatically. An optional Nginx layer load-balances client traffic across
both nodes.

> **Honesty note.** Everything marked *verified* in this repository was executed
> in this environment and the output is reproducible with
> `python scripts/verify_cluster.py`. Everything requiring AWS credentials or
> Docker is marked **NOT VERIFIED** and was never claimed otherwise. See
> [`docs/COMPLIANCE.md`](docs/COMPLIANCE.md).

---

## 1. Project overview

CloudArchive is a document archive where the storage layer is Amazon S3 and the
application layer is a pair of cooperating web nodes. A user uploads a file
through either node; the bytes go to S3, the metadata record goes to S3, and the
document immediately appears on both nodes because neither keeps its own copy of
the archive index.

The distributed behaviour is not decorative: killing the leader really does
trigger a timeout, an election, a term increment and a new coordinator, and the
survivor continues serving the same archive.

## 2. Objectives and scope

**Delivered**

1. Upload to a real S3 bucket with server-side encryption and no static keys.
2. Full document management: list, search, category filter, date filter, detail,
   presigned access link, delete.
3. Two independent nodes with a real Bully election (ELECTION / OK / COORDINATOR).
4. Heartbeat monitoring with automatic re-election after leader death.
5. Multithreaded request handling with an explicit concurrency proof.
6. Optional Nginx `least_conn` load balancing.
7. Five-view web interface driven entirely by live API state.
8. Automated tests, a two-process cluster verifier, and complete documentation.

**Out of scope** — versioning of document content, multi-tenant accounts, document
editing, full-text search inside file bodies, and three-or-more-node quorum. Each
of these is named in section 22 rather than silently missing.

## 3. Architecture overview

```
                  browser
                     │
                     ▼
        ┌────────────────────────────┐
        │ Nginx :80  (bonus profile) │  least_conn
        │ location /internal/ → 403  │
        └──────────┬─────────────────┘
        ┌──────────┴───────────┐
        ▼                      ▼
 ┌──────────────┐       ┌──────────────┐
 │ node1 :5000  │◄─────►│ node2 :5000  │
 │ priority 10  │  HTTP │ priority 20  │
 │ 1 worker ×16 │       │ 1 worker ×16 │
 └──────┬───────┘       └──────┬───────┘
        └──────────┬───────────┘
                   ▼
        ┌────────────────────┐
        │  AWS S3 (one bucket)│
        │  documents/<id>/<f> │
        │  meta/<id>.json     │
        └────────────────────┘
```

Full detail, including the process model and the reason for exactly one Gunicorn
worker, is in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## 4. Technology stack

| Layer | Choice | Why |
|---|---|---|
| Web framework | Flask 3.0 | Small surface, explicit routes, easy to audit |
| WSGI server | Gunicorn (1 worker × 16 threads) | Threads for concurrency, one process for one election state |
| Object storage | AWS S3 via boto3 | Durable shared state between nodes |
| Credentials | EC2 instance role (IMDSv2) | No key in code, image or compose file |
| Inter-node transport | `requests` over HTTP | The election must be visible and testable |
| Load balancer | Nginx 1.27 (`least_conn`) | Bonus requirement, isolated behind a profile |
| Frontend | Server-rendered shell + vanilla JS | No build step in the image; state always from the API |
| Tests | pytest | 9 test modules, S3 replaced in memory |
| Container | `python:3.12-slim`, non-root UID 10001 | Small image, no root process |

## 5. Project structure

```
CloudArchive/
├── app/
│   ├── __init__.py              # application factory, error handlers, page routes
│   ├── config.py                # environment parsing + production validation
│   ├── distributed/
│   │   ├── node.py              # single source of truth for cluster state
│   │   ├── bully.py             # ELECTION / OK / COORDINATOR
│   │   ├── heartbeat.py         # liveness detection + unattended recovery
│   │   └── leader_manager.py    # cluster view composed from live probes
│   ├── routes/
│   │   ├── upload.py            # POST /api/upload
│   │   ├── documents.py         # list, detail, link, delete, stats
│   │   └── monitoring.py        # health, cluster, election, /internal/*
│   ├── services/
│   │   ├── s3_service.py        # key layout, verify, presign, error classification
│   │   └── document_service.py  # upload/rollback rules, listing, delete
│   ├── utils/                   # validators, logger, internal-endpoint guard
│   ├── templates/               # base shell + 5 pages + 404
│   └── static/                  # css + js
├── tests/                       # 9 modules, S3 replaced in memory
├── scripts/
│   ├── start.sh                 # two local processes, no Docker
│   ├── test_cluster.sh          # tests + static checks + cluster verification
│   ├── verify_cluster.py        # real election/crash/recovery proof
│   └── cleanup.sh               # guarded AWS teardown
├── nginx/nginx.conf             # least_conn, /internal/ 403
├── iam/ec2-s3-least-privilege.json
├── iam/render-policy.sh
├── Dockerfile
├── docker-compose.yml
├── requirements.txt / requirements-dev.txt
├── pytest.ini
├── .env.example
└── docs/                        # architecture, API, deployment, demo, oral, compliance
```

## 6. Distributed system design — Bully algorithm

Implemented in `app/distributed/bully.py` over real HTTP POSTs.

**Message flow**

1. A node that suspects the coordinator is gone sends `ELECTION` carrying its own
   priority to every peer whose configured priority is **strictly higher**.
2. A higher-priority peer replies `OK` and starts its own election, so the contest
   escalates upward until it reaches the highest live node.
3. A node that received `OK` does **not** claim leadership; it waits for a
   `COORDINATOR` announcement.
4. The highest live node receives no `OK`, announces `COORDINATOR` to every peer
   and becomes leader for a new term.

**Three guards that make it survive restarts**

| Situation | Guard |
|---|---|
| A node reboots and starts a contest while the leader is healthy | The live leader re-asserts itself, in a term ≥ the challenger's, so its own announcement is not rejected as stale |
| Two nodes claim the same term | The higher `(priority, node_id)` pair wins, deterministically |
| A node outranks the current leader and joins | It adopts the current term first, then elects, so the incumbent accepts a *newer* term instead of fighting |

**Verified message trace** (`scripts/verify_cluster.py`, 14/14 checks):

```
node2 (priority 20) is coordinator for term 2
node1 (priority 10) reports the same leader and term
SIGKILL node2  →  node1 promotes itself at term 6 after the heartbeat timeout
node2 restarts →  resumes leadership at term 7 (legitimate higher-term hand-over)
node1 accepts leader 2 at term 7
```

## 7. Heartbeat monitoring and fault tolerance

`app/distributed/heartbeat.py` runs one daemon supervisor thread per process.

* **Leader path** — every `HEARTBEAT_INTERVAL_SECONDS` (default 2 s) it POSTs
  `/internal/heartbeat` with `{term, leader_id, priority}` to every peer.
* **Follower path** — it checks how long since the last heartbeat. After
  `FAILURE_TIMEOUT_SECONDS` (default 6 s) it does **not** immediately elect:
  it probes the peer's `/api/node/status` once, so a single dropped packet cannot
  trigger a false election. If the peer really is gone, it runs the election.
* **No leader known** — starts a contest immediately.
* **Stalled contest** — an election or a wait exceeding `ELECTION_TIMEOUT_SECONDS`
  (default 8 s) is retried, so a winner that dies mid-contest cannot freeze the
  cluster.
* **Boot synchronisation** — a starting node adopts the newest term it can see
  before deciding anything, so a restart cannot fabricate a competing term.
* **Exception safety** — every tick is wrapped: the supervisor thread never dies.

Timing relationship enforced by configuration validation:
`FAILURE_TIMEOUT ≥ 2 × HEARTBEAT_INTERVAL`. A configuration that violates it is
reported at startup.

## 8. Leader election vs load balancing

These are two different mechanisms and the report must not conflate them.

| | Leader election (Bully) | Load balancing (Nginx) |
|---|---|---|
| Question answered | *Who coordinates?* | *Which node serves this request?* |
| Layer | Application (`app/distributed`) | Reverse proxy (`nginx/nginx.conf`) |
| Algorithm | Priority comparison + term numbers | Round-robin / `least_conn` |
| Effect of a node dying | A survivor is elected coordinator | Traffic goes to the remaining `upstream` |
| Visible evidence | `leader_id`, `term`, coordination log | `X-Served-By` header changes per request |
| Needed for correctness | Yes | No — it is a bonus |

Both nodes serve reads and writes at all times. The leader does not own the data
and is not a write bottleneck; it is the coordinator whose liveness the followers
watch. With Nginx enabled, the client talks to port 80 and never sees the
election.

## 9. Split-brain mitigation and its limits

**What is mitigated**

* Monotonic terms: a `COORDINATOR` or `HEARTBEAT` frame with `term < current` is
  rejected, so an old leader cannot reclaim authority after being replaced.
* Leader re-assert: a live leader answering a stale `ELECTION` keeps leadership
  and publishes its term, ending the contest in one round trip.
* Deterministic tie-break: equal terms are resolved by `(priority, node_id)`, so
  two claimants cannot both be accepted by a third party.
* Durable data lives in S3, outside both nodes, so a leadership dispute never
  corrupts the archive.

**What is honestly not solved**

With exactly two nodes there is **no majority quorum**. In a true network
partition — the leader cannot reach the follower *and* the follower's election
messages also fail — both nodes can briefly consider themselves authoritative.
The guards above collapse that window on the next successful message exchange,
but they cannot eliminate it. Eliminating it requires three or more nodes and a
majority vote (Raft/Paxos-style). This is stated as a limitation, not hidden.

## 10. AWS S3 integration and IAM role

**Key layout**

```
s3://<bucket>/documents/<doc_id>/<sanitised filename>   # the bytes
s3://<bucket>/meta/<doc_id>.json                        # the metadata record
```

**Upload is verified, not assumed**

1. Upload with `ServerSideEncryption=AES256` and the detected content type.
2. `head_object` re-reads the stored object.
3. `ContentLength` must equal the measured upload size; a mismatch deletes the
   object and returns 503.
4. The metadata record is written; if that fails, the object is deleted so no
   orphan remains.
5. Only then is `201 Created` returned.

**Credentials**

`boto3.client("s3", region_name=...)` takes no key arguments, so boto3 walks its
default provider chain and, on EC2, obtains rotating temporary credentials from
the instance role through IMDSv2. A test asserts that no `aws_access_key_id` or
`aws_secret_access_key` appears in the service module, and a repository scan
rejects real access-key identifiers.

**Least-privilege policy** — [`iam/ec2-s3-least-privilege.json`](iam/ec2-s3-least-privilege.json)

| Statement | Grants |
|---|---|
| `ListOnlyThisBucket` | `s3:ListBucket`, `s3:GetBucketLocation` on this bucket only |
| `ReadWriteDocumentsAndMetadataOnly` | `PutObject`, `GetObject`, `DeleteObject` under `documents/*` and `meta/*` only |
| `DenyInsecureTransportBucket` / `…Objects` | Denies any `s3:*` over plain HTTP |

No `s3:*`, no wildcard resource, no permission on any other bucket.

## 11. Multithreading and concurrency

* Gunicorn runs **1 worker × 16 threads** (`--threads ${WEB_THREADS}`). Each S3
  call releases the GIL while waiting on the socket, so other threads keep
  serving during an upload.
* Inter-node calls use short timeouts (1.5 s) so a hung peer cannot pin a thread.
* Shared state is guarded: `NodeState` uses one `RLock`, the activity feed uses
  its own lock, and the escalation path uses a cooldown lock to prevent an
  election storm from concurrent triggers.
* **Proof**: `tests/test_concurrency.py` fires 8 simultaneous uploads through
  separate clients and asserts 8 distinct document ids, 8 distinct object keys,
  16 S3 objects, and byte-for-byte content integrity; another test runs uploads
  and deletes concurrently and asserts no metadata is left without its object.

*Why one worker and not `--workers 4`*: election state is per process. Multiple
workers in one container would each hold a separate leader view and the same
container would give contradictory answers. Redundancy comes from the second
container; concurrency comes from threads.

## 12. Data model

**Metadata record** (`meta/<doc_id>.json`)

| Field | Example | Notes |
|---|---|---|
| `id` | `doc_9f3c1a77b204` | `doc_` + 12 hex chars; validated on every lookup |
| `name` | `Quarterly Financial Report` | ≤ 120 chars |
| `description` | `Budget and forecast` | ≤ 500 chars |
| `category` | `Reports` | One of Reports, Contracts, Invoices, Research, Other |
| `filename` | `quarterly-report.pdf` | Sanitised |
| `extension` | `.pdf` | Lower-case |
| `content_type` | `application/pdf` | Canonical, derived from the extension |
| `size_bytes` | `284133` | From `head_object`, not from the request |
| `etag` | `9b2cf5…` | S3 ETag |
| `encryption` | `AES256` | Confirms SSE was applied |
| `bucket` | `cloudarchive-…` | For `s3://` display |
| `object_key` | `documents/doc_…/file.pdf` | Exact location |
| `uploaded_at` | `2026-12-02T10:31:07Z` | UTC, second precision |
| `uploaded_by_node` | `1` | Which node accepted the upload |

Storing the record in S3 rather than in process memory is what makes the two
nodes replicas of one archive instead of two independent archives.

## 13. API reference

Complete request/response documentation: [`docs/API.md`](docs/API.md).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/upload` | Multipart upload (field `file`) |
| `GET` | `/api/documents` | List with `q`, `category`, `from`, `to` |
| `GET` | `/api/documents/<id>` | Detail + inline and download links |
| `GET` | `/api/documents/<id>/link` | Fresh presigned URL (`disposition`) |
| `DELETE` | `/api/documents/<id>` | Delete metadata then object |
| `GET` | `/api/stats` | Dashboard aggregates + recent activity |
| `GET` | `/api/health` | Liveness (never touches S3) |
| `GET` | `/api/ready` | Readiness incl. `head_bucket` |
| `GET` | `/api/node/status` | This node's role, term, peers, counters |
| `GET` | `/api/cluster/status` | Both nodes, probed live |
| `GET` | `/api/leader` | Coordinator and term |
| `GET` | `/api/monitoring` | Cluster + storage + archive in one call |
| `POST` | `/api/election/start` | Trigger a contest manually (400 with no peers) |
| `GET` | `/api/messages` | Coordination log |
| `POST` | `/internal/heartbeat` `/internal/election` `/internal/coordinator` | Token-protected, private-source only |
| `POST` | `/api/admin/seed` | Idempotent sample documents |
| `GET` | `/api/admin/check/<id>` | Independent S3 re-read proof |

**Status code contract**

| Code | Meaning |
|---|---|
| 201 | Stored and verified (a presign failure still returns 201, with a warning) |
| 400 | Invalid input: missing file, empty file, bad category, bad id, bad filter |
| 403 | The instance role may not perform this S3 action |
| 404 | No such document or endpoint |
| 413 | Payload larger than `MAX_UPLOAD_MB` |
| 415 | Extension not in the allow-list |
| 503 | Storage unavailable / verification failed / link could not be minted |

## 14. Web interface

| View | Route | Live data |
|---|---|---|
| Dashboard | `/` | 4 metrics, cluster card, storage card, recent documents, category distribution, activity feed |
| Upload | `/` (panel) | Drag-and-drop, real XHR progress, per-file result with document id |
| Documents | `/documents` | Search, category and date filters, delete with confirmation |
| Document detail | `/documents/<id>` | Full metadata, `s3://` location, fresh link per click, download |
| System monitoring | `/monitoring` | Node cards, roles and priorities, coordination log, timing panel, manual election button |

All values are read from the API on load and on a poll interval (5 s dashboard,
3 s monitoring). There are no hard-coded statistics. Each response carries
`X-Served-By`, so opening the same page through Nginx shows which container
answered.

## 15. Running locally without Docker

The fast path for development and for the oral demo.

```bash
cd CloudArchive
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

# optional: real S3
cp .env.example .env      # then set S3_BUCKET and a strong INTERNAL_TOKEN

./scripts/start.sh        # node 1 :8000, node 2 :8001
```

`scripts/start.sh` validates the configuration, generates a random internal token
if none is provided, and launches two separate processes with logs in
`/tmp/cloudarchive-node1.log` and `/tmp/cloudarchive-node2.log`. Use
`./scripts/start.sh --single` for one node without election.

Stop with `pkill -f "python3 run.py"`.

## 16. Docker deployment

```bash
cp .env.example .env
# set S3_BUCKET, and INTERNAL_TOKEN to output of:
#   python3 -c "import secrets; print(secrets.token_urlsafe(48))"

docker compose up -d --build      # node1 :8000, node2 :8001
docker compose --profile bonus up -d   # add Nginx on :80
docker compose logs -f node1
docker compose down
```

Why `8000:5000` and `8001:5000`: both containers listen on **5000 internally**
(the app's own port, used by health checks and inter-node URLs), and the host
ports differ so both are reachable from the browser. Using `5000:5000` twice
would make the second container fail to bind.

`ENVIRONMENT=production` (the compose default) makes the app **refuse to boot**
with a placeholder token, an invalid bucket name, or missing peer priorities,
instead of failing during the demonstration.

## 17. AWS deployment

Full procedure, including IAM creation, security groups and verification steps:
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

Summary:

1. Create a private S3 bucket (`--region` matching `AWS_REGION`).
2. Create an IAM role `CloudArchiveEC2Role`, attach
   `iam/ec2-s3-least-privilege.json` (rendered by `./iam/render-policy.sh <bucket>`).
3. Launch an EC2 instance with that role attached; **no access keys anywhere**.
4. Install Docker and the Compose plugin; copy the project; `docker compose up -d`.
5. Allow inbound 80/8000/8001 from your address only; never expose `/internal/`.
6. Verify with `/api/ready` (must report `connected: true` and
   `credential_source: instance-role`) and by downloading a document.

**This procedure was not executed here** — no AWS credentials were available in
this environment. Do not present it as verified.

## 18. Nginx load balancing (bonus)

```bash
docker compose --profile bonus up -d
for i in 1 2 3 4; do curl -sI http://localhost/api/health | grep -i x-served-by; done
```

Expected: alternating `node1` / `node2`.

Configuration highlights (`nginx/nginx.conf`):

* `upstream cloudarchive_nodes { least_conn; server node1:5000 …; server node2:5000 …; }`
* `location /internal/ { return 403; }` — **first rule**, so node-to-node traffic
  can never be reached from the internet;
* `client_max_body_size 26m` — slightly above the app's 25 MB limit so Flask, not
  Nginx, returns the JSON 413 the UI can display;
* `proxy_next_upstream error timeout http_502 http_503` — retries the other node
  when one is down;
* `add_header X-Upstream-Addr …` — makes the chosen backend visible.

`least_conn` is chosen over round-robin because a large upload holds a connection
open; sending the next request to the less busy node keeps latency even.

## 19. Testing and verification

```bash
python -m pytest -q            # unit + integration, no AWS calls
python scripts/verify_cluster.py   # two real processes, real election
./scripts/test_cluster.sh      # both, plus static checks
```

**What the test suite covers** (9 modules)

| Module | Focus |
|---|---|
| `test_validation.py` | Filename sanitisation, extension allow-list, size limits, ids |
| `test_s3.py` | Key layout, verify-on-read, presign disposition, error classification |
| `test_upload.py` | 201 path, 400/413/415/503, rollback on mismatch, presign-failure-still-201 |
| `test_documents.py` | List, search, filters, detail, link, delete, stats, 403 vs 503 |
| `test_election.py` | Escalation, OK/NO, term guards, tie-break, stale re-assert, settle race |
| `test_heartbeat.py` | Timeout election, false-positive guard, stalled recovery, boot sync |
| `test_concurrency.py` | 8 parallel uploads, unique keys, concurrent upload/delete consistency |
| `test_security_config.py` | Config validation, production fail-fast, no credentials, `/internal/` guard |
| `test_integration.py` | Full lifecycle, all five views, monitoring, seed, outage behaviour |

The suite replaces only the S3 transport with an in-memory implementation; all
application logic, routing, validation and rollback paths are the real ones.
Tests never contact AWS.

**Cluster verification** — `scripts/verify_cluster.py` starts `run.py` twice as
separate OS processes on 8101/8102, waits for consensus, sends `SIGKILL` to the
leader, and asserts the takeover and the rejoin. It prints one `PASS`/`FAIL` line
per property and exits non-zero on any failure, so its output can be quoted
directly.

**What is NOT verified here**

| Item | Reason |
|---|---|
| `docker build` / `docker compose up` | Docker is not installed in this environment |
| Two-container networking and health checks | Same |
| Nginx runtime balancing | Nginx is not installed; only the configuration was reviewed |
| Live S3 upload / download | No AWS credentials |
| IAM role and IMDSv2 behaviour | Requires a real EC2 instance |
| EC2 deployment | Same |

The configuration files for all of these are complete and internally consistent,
but "written and reviewed" is not "executed", and this document says so.

## 20. Team distribution (3 students)

A defensible split with no overlap and no passenger. Adjust names before
submission; the work packages are what matter.

| Student | Role | Deliverables |
|---|---|---|
| **Student 1** | Storage & backend | `app/services/s3_service.py`, `app/services/document_service.py`, `app/routes/upload.py`, `app/routes/documents.py`, `iam/*`, upload verification and rollback |
| **Student 2** | Distributed systems | `app/distributed/node.py`, `bully.py`, `heartbeat.py`, `leader_manager.py`, `app/routes/monitoring.py`, `scripts/verify_cluster.py` |
| **Student 3** | Platform, UI & QA | `Dockerfile`, `docker-compose.yml`, `nginx/nginx.conf`, `app/templates`, `app/static`, `tests/*`, `scripts/*`, README and demo |

Shared responsibilities: code review of each other's modules before merging, and
each student must be able to explain the *whole* system, not only their part —
the oral exam questions in `docs/ORAL_EXAM.md` are not partitioned by role.

## 21. Cleanup

`scripts/cleanup.sh` removes the resources this project creates. It is
deliberately awkward to run because it deletes real data:

```bash
./scripts/cleanup.sh --dry-run   # show the plan, change nothing
./scripts/cleanup.sh             # interactive; every step needs confirmation
```

Guards:

1. It calls `aws sts get-caller-identity` first and prints the account and ARN; if
   identity cannot be determined it **refuses to continue**.
2. Instance ids must match `i-[0-9a-f]{8,17}` **and** carry a `Name` tag containing
   `cloudarchive`; anything else is refused.
3. The bucket name must be **re-typed** by hand.
4. Versioned buckets are purged with `list_object_versions` +
   `delete_objects`, because `aws s3 rm` leaves delete markers behind and the
   bucket then cannot be deleted.
5. The final destructive step requires the literal word `yes`.

Manual checklist if you prefer the console:

- [ ] `docker compose down --remove-orphans`
- [ ] Terminate the EC2 instance
- [ ] Empty the bucket (including versions) and delete it
- [ ] `aws iam delete-role-policy --role-name CloudArchiveEC2Role --policy-name CloudArchiveS3LeastPrivilege`
- [ ] Delete the role if nothing else uses it
- [ ] Remove the security group and any key pair created for this project
- [ ] Confirm in Billing that no instance or bucket remains

## 22. Known limitations

1. **Split-brain is bounded, not eliminated** — two nodes give no quorum; see
   section 9 for the exact window and why a third node would be required.
2. **Single worker per container by design** — horizontal scale by adding nodes,
   not workers, because election state is in-process.
3. **No document update/versioning** — the API is create, read, delete.
4. **Metadata listing reads every record** — fine for a course-scale archive;
   at thousands of documents this should move to an index (DynamoDB or S3
   Inventory).
5. **`/internal/*` relies on a shared token and a private-source check** — it is
   not mTLS. Adequate inside one Docker network; TLS would be required across
   hosts.
6. **Presigned links expire after 15 minutes** — by design; the UI mints a fresh
   one on each click.
7. **Verification gaps** — Docker, Nginx runtime, live S3, IAM and EC2 were not
   executed in this environment. See the table in section 19 and
   `docs/COMPLIANCE.md`.

---

## Quick reference

| Task | Command |
|---|---|
| Run tests | `python -m pytest -q` |
| Prove the cluster | `python scripts/verify_cluster.py` |
| Full check | `./scripts/test_cluster.sh` |
| Run two local nodes | `./scripts/start.sh` |
| Run containers | `docker compose up -d --build` |
| Add load balancer | `docker compose --profile bonus up -d` |
| Render IAM policy | `./iam/render-policy.sh <bucket-name>` |
| Cleanup | `./scripts/cleanup.sh` |