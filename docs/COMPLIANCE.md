# CloudArchive — Compliance Table (historical snapshot)

> **Superseded.** The authoritative, up-to-date compliance record is
> `FINAL_AUDIT_REPORT.md` at the repository root. This file is kept because it
> documents the state *before* the official `/upload` route was added and before
> Nginx was executed for real; its numbers are therefore pessimistic. Where the
> two disagree, `FINAL_AUDIT_REPORT.md` wins.

**Status vocabulary used in this document**

| Label | Meaning |
|---|---|
| **PASS** | Implemented and *executed* in this environment; reproducible with a command in this repository |
| **PARTIAL** | Implemented but only partly exercised (for example unit-tested without the real external service) |
| **NOT VERIFIED** | Code/configuration written and reviewed, but never executed here because the environment lacks the tool or credential |
| **FAIL** | Not met |

There is no row marked PASS that was not actually run. The overall compliance
figure is deliberately **not 100%**, because six requirements depend on AWS or
Docker and neither is available in this environment.

---

## 1. Core requirement compliance

| # | Requirement | Status | Evidence | Command to reproduce |
|---|---|---|---|---|
| 1 | Upload documents to real AWS S3 with boto3 | **PARTIAL** | `app/services/s3_service.py` uses `upload_fileobj` with SSE; the full path is exercised against an in-memory S3 double | `python -m pytest tests/test_s3.py tests/test_upload.py` |
| 2 | IAM Role on EC2, no access keys in code | **NOT VERIFIED** | Code creates the client with no key arguments; repo scan for key ids passes; instance-role detection implemented | `python -m pytest tests/test_security_config.py` |
| 3 | List / search / filter by category and date | **PASS** | 21 tests cover list, search, combined filters, date bounds | `python -m pytest tests/test_documents.py` |
| 4 | Detail view with real metadata | **PASS** | `GET /api/documents/<id>` returns metadata + `s3://` location | `python -m pytest tests/test_documents.py::test_detail_includes_storage_location_and_links` |
| 5 | Presigned access links | **PASS** | Inline and attachment dispositions; 15-min TTL; fresh link per click | `python -m pytest tests/test_documents.py -k link` |
| 6 | Delete document | **PASS** | Metadata-first delete; object removal; orphan warning path | `python -m pytest tests/test_documents.py -k delete` |
| 7 | Two independent containers | **NOT VERIFIED** | `docker-compose.yml` defines `node1`, `node2`, separate ports and identities; Docker is not installed here | `docker compose config` (not runnable here) |
| 8 | Real HTTP Bully algorithm (ELECTION/OK/COORDINATOR) | **PASS** | 23 algorithm tests **plus** two real processes passing 14/14 checks including a live crash | `python scripts/verify_cluster.py` |
| 9 | Real heartbeat monitoring | **PASS** | Heartbeat frames sent/received over HTTP; age computed from real arrivals; 15 heartbeat tests | `python -m pytest tests/test_heartbeat.py` |
| 10 | Automatic re-election after leader death | **PASS** | Real `SIGKILL` on the leader process; survivor promoted at a higher term | `python scripts/verify_cluster.py` |
| 11 | Fault tolerance / service continuity | **PARTIAL** | Survivor keeps serving and the archive is intact (metadata in S3); uploads during the outage were not exercised against real S3 | `python scripts/verify_cluster.py` |
| 12 | Split-brain mitigation via shared/durable state | **PARTIAL** | Terms, re-assert and priority tie-break implemented and tested; the two-node quorum limitation is documented, not eliminated | `python -m pytest tests/test_election.py -k "stale or weaker or reassert"` |
| 13 | Multithreading for concurrent uploads | **PASS** | 1 worker × 16 threads; 8 parallel uploads → 8 unique keys, verified bytes | `python -m pytest tests/test_concurrency.py` |
| 14 | Nginx load balancing (bonus) | **NOT VERIFIED** | `nginx/nginx.conf` reviewed: `least_conn`, `/internal/ → 403` first, retry-on-error; Nginx not installed here | `./scripts/test_cluster.sh` (skips with an explicit notice) |

## 2. Web interface compliance

| # | View | Status | Evidence |
|---|---|---|---|
| 15 | Dashboard with live metrics | **PASS** | `templates/dashboard.html` + `dashboard.js`; values from `/api/monitoring` and `/api/documents` |
| 16 | Upload page with progress | **PASS** | Drag-and-drop, XHR progress, per-file result, real document id returned |
| 17 | Document management (table + filters) | **PASS** | Search, category, date range, delete dialog |
| 18 | Document detail | **PASS** | Full metadata, `s3://` location, open/download with fresh links |
| 19 | System monitoring | **PASS** | Node cards, roles, priorities, term, coordination log, timing panel, manual election |
| 20 | All pages render and return HTML | **PASS** | `test_every_document_view_renders` covers `/`, `/documents`, `/monitoring`, `/documents/<id>`, plus 404 |

## 3. Engineering quality compliance

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 21 | Automated tests | **PASS** | 181 tests in 9 modules, all green |
| 22 | Integration test of the full lifecycle | **PASS** | upload → list → search → detail → link → delete → 404 |
| 23 | Real cluster verification script | **PASS** | 14/14 checks, two OS processes, real `SIGKILL` |
| 24 | Configuration validation with fail-fast | **PASS** | Production refuses to boot on weak token, bad bucket, missing peer priority |
| 25 | No secrets in the repository | **PASS** | Runtime-assembled marker scan of `app/`, `scripts/`, `iam/`; `.env` git-ignored |
| 26 | Internal endpoints protected | **PASS** | Token (constant-time) + private-source check; Nginx `403` rule asserted |
| 27 | Error handling without leaking internals | **PASS** | Classified reason codes; error handlers return safe JSON |
| 28 | Cleanup procedure with guards | **PARTIAL** | `scripts/cleanup.sh` written with identity precheck, id-format and Name-tag checks, retyped bucket, version purge; not executed (no AWS) |
| 29 | Documentation set | **PASS** | README (22 sections), ARCHITECTURE, API, DEPLOYMENT, DEMO, ORAL_EXAM, COMPLIANCE, AUDIT_REPORT |

## 4. Deployment compliance (environment-limited)

| # | Requirement | Status | Blocker |
|---|---|---|---|
| 30 | `docker build` succeeds | **NOT VERIFIED** | Docker is not installed in this environment |
| 31 | `docker compose up` starts both nodes healthy | **NOT VERIFIED** | Same |
| 32 | Container-to-container election | **NOT VERIFIED** | Same; the same code path passed with two host processes on 8101/8102 |
| 33 | Live upload into a real bucket | **NOT VERIFIED** | No AWS credentials available |
| 34 | IAM role actually assumed (IMDSv2) | **NOT VERIFIED** | Requires a real EC2 instance |
| 35 | Nginx alternating `X-Served-By` | **NOT VERIFIED** | Nginx not installed; configuration reviewed only |
| 36 | EC2 deployment end to end | **NOT VERIFIED** | No AWS account access in this environment |

## 5. Honest summary

| Area | Counted | PASS | PARTIAL | NOT VERIFIED |
|---|---|---|---|---|
| Core requirements (1–14) | 14 | 8 | 3 | 3 |
| Web interface (15–20) | 6 | 6 | 0 | 0 |
| Engineering quality (21–29) | 9 | 8 | 1 | 0 |
| Deployment (30–36) | 7 | 0 | 0 | 7 |
| **Total** | **36** | **22** | **4** | **10** |

**Statement for the report**

> 22 of 36 checked requirements were executed and passed in the development
> environment. 4 are implemented and unit-tested but depend on an external service
> for full proof. 10 require Docker or AWS and were deliberately left unverified
> rather than reported as passing. The distributed core — election, heartbeat,
> automatic re-election, term-based split-brain mitigation — was proven with two
> real independent processes and a real `SIGKILL`, not with mocks.

**What would move the remaining rows**

1. Run `docker compose up -d --build` on any Docker host, then rerun
   `python scripts/verify_cluster.py` against ports 8000/8001.
2. Attach the IAM role to an EC2 instance and check `/api/ready` reports
   `credential_source: instance-role`.
3. Upload one document, read it through the other node, and confirm
   `/api/admin/check` reports `size_matches: true`.
4. Enable the `bonus` profile and confirm `X-Served-By` alternates.

Until those four are done and recorded, rows 30–36 stay **NOT VERIFIED**.