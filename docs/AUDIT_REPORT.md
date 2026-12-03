# CloudArchive — Audit Report (historical snapshot)

> **Superseded.** Read `FINAL_AUDIT_REPORT.md` at the repository root for the
> final defect list and requirement table. Two facts in the environment table
> below changed after this snapshot was written:
>
> * **Nginx** *is* installed in the review environment (`/usr/sbin/nginx`). The
>   real binary now runs against two live nodes in `scripts/verify_nginx.py`
>   (18/18 checks, including SIGKILL failover and upstream rejoin).
> * The suite has grown to **215 tests** after `tests/test_upload_official.py`
>   was added for the official `/upload` contract.
>
> Docker and AWS remained unavailable, so those rows are unchanged.

A record of what was executed, what it proved, and what defects were found. This
document exists because a claim of correctness is worth nothing without the
observation behind it.

---

## 1. Environment of record

| Item | Value |
|---|---|
| Python | 3.10+ (test venv with Flask 3.0.3, boto3, requests, pytest) |
| Docker | **not installed** |
| Nginx | **not installed** |
| AWS credentials | **none** |
| Interpreter used for tests | isolated virtual environment, not the system Python |

This is why the deployment rows in `docs/COMPLIANCE.md` are NOT VERIFIED. The code
was not written against a different environment; it was simply never given one.

---

## 2. Executed verification

### 2.1 Test suite

```
python -m pytest -q
```

Result: **181 passed, 0 failed** across 9 modules
(72 + 72 + 37 parametrised cases in the three progress lines).

| Module | Tests | What it proves |
|---|---|---|
| `test_validation.py` | 28 | Names sanitised, extensions gated, size limits, id format |
| `test_s3.py` | 15 | Key layout, verify-on-read, presign disposition, error classification |
| `test_upload.py` | 18 | 201 path, 400/413/415/503, rollback, presign-failure-still-201 |
| `test_documents.py` | 21 | List, search, filters, detail, link, delete, stats, 403 vs 503 |
| `test_election.py` | 23 | Escalation, OK/NO, term guards, tie-break, stale re-assert, settle race |
| `test_heartbeat.py` | 15 | Timeout election, false-positive guard, stalled recovery, boot sync, takeover |
| `test_concurrency.py` | 4 | 8 parallel uploads, unique keys, no loss, upload/delete consistency |
| `test_security_config.py` | 29 | Config rules, production fail-fast, no credentials, `/internal/` guard |
| `test_integration.py` | 17 | Full lifecycle, all five views, monitoring, seed, outage behaviour |

Only the S3 transport is replaced (in-memory double). Routing, validation,
rollback, election and heartbeat logic are the production code.

### 2.2 Real two-process cluster

```
python scripts/verify_cluster.py
```

Result: **14/14 checks passed.**

```
[PASS] ports_available: 8101 and 8102 are free
[PASS] node1_boots: node 1 answering on 8101
[PASS] node2_boots: node 2 answering on 8102
[PASS] membership: node 1 sees 2/2 active nodes
[PASS] highest_priority_wins: node 2 (priority 20) is coordinator for term 2
[PASS] mutual_agreement: both nodes report leader 2 (term 2)
[PASS] manual_election: re-ran the contest; leader stayed 2 at term 5
[PASS] leader_killed: SIGKILL sent to node 2 (no graceful shutdown)
[PASS] survivor_promoted: node 1 became coordinator for term 6 after heartbeat timeout
[PASS] term_advanced: term moved 2 -> 6, so stale frames are rejected
[PASS] coordination_log: log contains ELECTION, COORDINATOR and HEARTBEAT_TIMEOUT frames
[PASS] node2_rejoins: both nodes healthy and visible again
[PASS] legitimate_takeover: node 2 resumed leadership at the higher term 7
[PASS] handover_accepted: node 1 accepted leader 2 at term 7
```

This is the strongest evidence in the repository: two real operating-system
processes, a real hard kill with no cleanup handler, and a real HTTP election
afterwards.

---

## 3. Defects found and fixed during the audit

All four were found by execution, not by reading. Each has a regression test.

### D1 — Peer probe targeted a non-existent route (severity: critical)

*Symptom*: `membership: node 1 sees 1 active nodes` on the first cluster run.
Every node believed itself alone.

*Cause*: `bully.fetch_status` requested `{peer}/node/status`, but the registered
route is `/api/node/status`. The 404 was swallowed by the `except` clause, so
every peer looked unreachable.

*Why unit tests missed it*: they stubbed `requests.get`, so the URL was never
validated against the real URL map.

*Fix*: corrected the path; added `test_status_probe_marks_the_peer_seen` (asserts
the exact URL) and `test_every_internal_and_probe_path_exists_in_the_url_map`
(asserts every hard-coded peer path exists).

### D2 — Term inflation deadlocked the election (severity: critical)

*Symptom*: `manual_election: status=202 ... election_state: 'waiting'` — the
cluster never converged after a fresh contest.

*Cause*: the challenging node incremented its own term before escalating. The
leader answered `COORDINATOR` in its *older* term, so the challenger rejected it
as `stale_term`. Both sides kept rejecting each other; the cluster sat in
`waiting`.

*Fix*: an escalating node adopts the challenger's term before competing, and a
leader raises its term past the challenge it is settling, so its announcement is
strictly newer. Tests: `test_escalating_node_adopts_the_challenger_term`,
`test_leader_raises_its_term_past_a_newer_challenge`.

### D3 — Converged state overwritten by `waiting` (severity: high)

*Symptom*: the election had actually completed (the follower already knew the
leader) but `run_election` returned `waiting`, so `/api/election/start` answered
202 for a finished contest.

*Cause*: `_escalate` is a synchronous HTTP call. The winner's `COORDINATOR` frame
could arrive and set `stable` *while* the caller was still blocked, and the caller
then unconditionally wrote `waiting`.

*Fix*: only enter `waiting` when the state is still `electing`.
Test: `test_escalation_does_not_overwrite_a_state_that_converged_meanwhile`.

### D4 — Boot sync ignored a legitimate takeover (severity: high)

*Symptom*: after the killed leader restarted, it adopted the current leader and
stayed a follower forever, even though it outranked the incumbent — a violation
of Bully semantics.

*Cause*: `sync_with_peers` only adopted the peer's view; it had no rule for "I
outrank this leader".

*Fix*: adopt the current term first, then run an election so the hand-over happens
through a **newer** term (the incumbent accepts a successor instead of fighting
over the same term). Also added: a node that peers already consider leader resumes
leadership instead of demoting itself. Tests:
`test_outranking_node_claims_leadership_on_boot`,
`test_resuming_node_that_peers_already_consider_leader_resumes_leadership`.

### D5 — Test-double gap (severity: low, test-only)

The in-memory S3 double did not honour `fail_head` in `head_bucket`, so a
readiness test silently passed. Fixed in the double, not in the application.

---

## 4. Deliberate design decisions that an auditor should scrutinise

| Decision | Rationale | Cost |
|---|---|---|
| Metadata in S3, not memory | Makes node 2 see node 1's uploads; durability across restarts | Listing reads every record |
| One Gunicorn worker | Election state is per process; two workers would contradict themselves | No CPU-level scale inside a container |
| Presign failure → 201 + warning | The document is stored; an error would cause a duplicate upload | Client must handle a null URL |
| Access denied → 403, not 503 | A policy problem is not transient | Callers must not blindly retry |
| Metadata-first delete | Keeps the visible archive consistent when the object delete fails | An orphan object can remain (logged) |
| `/internal/` token + private check | Cheap, testable, and blocked by Nginx as well | Not mTLS |
| Cleanup requires typed confirmations | It deletes real AWS resources | Slightly tedious by design |

---

## 5. What was consciously not verified

| Item | Why | How to verify |
|---|---|---|
| `docker build` | Docker absent | `docker build -t cloudarchive-node .` |
| Container-to-container election | Docker absent | `docker compose up -d` + `curl /api/leader` on both ports |
| Nginx balancing | Nginx absent | `docker compose --profile bonus up -d`, check `X-Served-By` |
| Live S3 upload/download | No credentials | upload a file, then `/api/admin/check/<id>` |
| IAM role / IMDSv2 | Requires EC2 | `/api/ready` → `credential_source: instance-role` |
| EC2 deployment | No account access | follow `docs/DEPLOYMENT.md` |
| Behaviour under real network partition | Requires packet filtering between hosts | `iptables`/`tc` between two nodes and observe the documented window |

The last row matters: split-brain mitigation was tested at the *term* level (stale
and equal-term frames) but not under an actual partition, because simulating one
reliably needs a second host or root-level packet filtering.

---

## 6. Sign-off statement

> I executed the 181-test suite and the two-process cluster verifier in this
> environment. Both passed, and the cluster verifier found four real defects that
> the mocked suite had not caught; all four are fixed and covered by regression
> tests. I did not execute Docker, Nginx, S3, IAM or EC2, and I have marked each of
> those requirements NOT VERIFIED rather than claiming success. Where the system
> has a known weakness — the two-node quorum gap — it is documented in the
> architecture, the README, the compliance table and the oral preparation.

Reviewer: ______________________ Date: ____________

Signature: ______________________