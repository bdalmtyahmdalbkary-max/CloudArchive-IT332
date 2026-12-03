# CloudArchive — Oral Examination Preparation (historical snapshot)

> **Superseded by `ORAL_QA.md`** at the repository root, which is the question set
> to rehearse from (48 answers, including the two-route upload decision and how to
> answer about what was *not* verified). This version holds extra distributed-systems
> background and stays useful as depth.

Answer shape used throughout: **claim → mechanism → evidence**. An examiner is
looking for the mechanism and for whether you know where your own system breaks.

---

## A. Distributed systems fundamentals

**A1. Why is this a distributed system and not one app run twice?**

Because three properties hold that a duplicated process does not have:

1. **Coordination** — the nodes talk to each other with a protocol (Bully:
   `ELECTION` / `OK` / `COORDINATOR`) and agree on one coordinator.
2. **Independent failure** — one node can die completely (`SIGKILL`, no cleanup)
   and the other detects it and takes over.
3. **Shared durable state** — both nodes read and write the same S3 bucket, so a
   document uploaded through one is visible through the other.

The second container alone would give none of that. The mechanism is in
`app/distributed/` and the evidence is `scripts/verify_cluster.py`, which kills a
real process and asserts the takeover.

**A2. What exactly is shared, and what is not?**

Shared: the S3 bucket — object bytes at `documents/<id>/<file>` and metadata at
`meta/<id>.json`.
Not shared: everything in memory — node id, priority, term, `leader_id`, heartbeat
clock, message buffer, request counters.

Consequence: a node restart loses its cluster state but never a document. That is
the correct trade-off, and it is why metadata went to S3 instead of a local dict.

**A3. What happens if both nodes crash at the same time?**

The archive is intact in S3. When both start, each syncs with the other at boot
(`sync_with_peers`), adopts the newest term it can see, and the higher-priority
node becomes coordinator. No data repair is needed because no data lived in the
processes.

**A4. Where is the single point of failure now?**

S3 and the region hosting it. If S3 is unavailable, both nodes return classified
503/403 responses and the archive is unreadable — correctly reported, not hidden.
Mitigation would be cross-region replication, out of scope here.

---

## B. Bully algorithm

**B1. Explain the algorithm as you implemented it.**

A node that suspects the coordinator is gone sends `ELECTION` with its own priority
to every peer whose configured priority is **strictly higher**.

* A higher-priority peer answers `OK` and starts its own election, so the contest
  escalates upward.
* A node that received `OK` does not claim leadership; it waits for a
  `COORDINATOR` announcement.
* The highest live node gets no `OK`, announces `COORDINATOR` to everyone, and
  becomes leader for a new term.

Code: `handle_election`, `_escalate`, `run_election`, `announce_all` in
`app/distributed/bully.py`.

**B2. Why compare priorities instead of node ids?**

Bully is defined on a total order. I use a configured integer priority so the
ordering is explicit and stable across restarts, and break ties on `node_id` so the
order stays total. If priorities were missing, every node would read `0` and elect
itself — which is why `Config.validate()` refuses to start without
`PEER_PRIORITIES`.

**B3. What stops a restarting node from stealing leadership?**

Three separate guards:

1. A live leader receiving a stale `ELECTION` re-asserts itself in a term at least
   as new as the challenger's, so its `COORDINATOR` frame is not rejected as stale.
2. A booting node calls `sync_with_peers` first and adopts the current term; if it
   outranks the incumbent it elects through a **new** term, so the incumbent
   accepts a legitimate successor instead of fighting over the same term.
3. Equal terms are resolved by `(priority, node_id)`, deterministically.

**B4. How do you prevent election storms?**

A cooldown of 0.4 s around escalation (`_ESCALATION_COOLDOWN`) so concurrent
triggers cannot multiply contests, plus an election/waiter timeout
(`ELECTION_TIMEOUT_SECONDS`) that retries a stalled contest at most once per
timeout.

**B5. A bug you found by testing, not by reading.**

Two, and both were found by the real two-process run, not by unit tests:

1. `fetch_status` probed `/node/status` while the route is `/api/node/status`, so
   every peer looked dead and the nodes never saw each other. Unit tests passed
   because they stubbed the HTTP call; the real run failed on `membership`.
2. **Term inflation**: a lower-priority challenger incremented its own term before
   escalating, so the leader's `COORDINATOR` frame looked stale and was rejected,
   leaving the cluster permanently in `waiting`. Fixed by having the escalating
   node adopt the challenger's term and the leader raise its term past the
   challenge it is settling.

This is the strongest answer available: it shows the test strategy was not
theatre.

---

## C. Heartbeat and failure detection

**C1. How does a follower know the leader died?**

The leader POSTs `/internal/heartbeat` every `HEARTBEAT_INTERVAL_SECONDS` (2 s).
The follower tracks the age of the last received heartbeat. Past
`FAILURE_TIMEOUT_SECONDS` (6 s) it acts.

**C2. Why not elect immediately at the timeout?**

Because one dropped packet is not a failure. At the timeout the follower probes the
peer's `/api/node/status` once; if the peer answers as leader, liveness is
re-confirmed and the clock resets. Only a failed probe starts an election. This
removes the most common false-positive failover.

**C3. Why must `FAILURE_TIMEOUT ≥ 2 × HEARTBEAT_INTERVAL`?**

So a single delayed or lost heartbeat cannot expire the timer. Configuration
validation enforces it and reports the violation at startup.

**C4. What if the winner dies in the middle of a contest?**

`_recover_stalled_election` retries any election or wait exceeding
`ELECTION_TIMEOUT_SECONDS` (8 s), so the cluster cannot freeze in `electing`.

**C5. What happens to the supervisor thread on an unexpected exception?**

Every tick is wrapped in `try/except` and logged; the thread never dies. If it did,
the node would silently stop detecting failures — the worst possible outcome.

**C6. How long does failover take, and why?**

Roughly `FAILURE_TIMEOUT` plus one HTTP round trip: 3–4 s with the demo timings,
6–8 s with the defaults. Measured in `verify_cluster.py` on a real `SIGKILL`.

---

## D. Split-brain

**D1. Can your system split-brain?**

Briefly, yes — and I will not claim otherwise. With two nodes there is no majority
quorum. In a true partition where the leader cannot reach the follower *and* the
follower's election messages also fail, both can momentarily believe they lead.

**D2. What limits the damage?**

* **Monotonic terms** — frames with an older term are rejected, so a replaced
  leader cannot reclaim authority.
* **Re-assert** — a live leader settles a stale contest in one round trip.
* **Deterministic tie-break** — `(priority, node_id)`, so two claimants cannot both
  be accepted.
* **Data outside the nodes** — the archive is in S3, so a dispute never corrupts
  documents.

**D3. How would you eliminate it?**

Three or more nodes with majority voting (Raft/Paxos): a leader needs votes from a
majority, so a partitioned minority cannot elect anyone. The Bully implementation
already iterates an arbitrary peer list, so a third node is a configuration change;
a real quorum protocol would mean replacing `bully.py`.

**D4. Why is split-brain worse than downtime?**

Because two writers can both accept conflicting state and neither knows it. Here
the write path is single-object and idempotent per document id, so the practical
risk is duplicated coordination, not corrupted documents — but I would still not
describe two nodes as split-brain-proof.

---

## E. Leader election vs load balancing

**E1. Are these the same thing?**

No.

| | Election | Load balancing |
|---|---|---|
| Question | Who coordinates? | Which node serves this request? |
| Layer | Application | Reverse proxy |
| Algorithm | Priority + term | `least_conn` |
| Failure effect | Survivor is elected | Traffic goes to the survivor |
| Evidence | `leader_id`, `term`, log | `X-Served-By` alternating |

Both nodes are always live and serve reads and writes. The leader is not a write
bottleneck and owns no data; it is the coordinator whose liveness is watched.

**E2. If Nginx already hides a dead node, why the election at all?**

Nginx can route around a dead container but cannot coordinate anything: it cannot
tell you who leads, it cannot give you a consistent term, and it has no notion of
durable shared state. It is a convenience in front of a system that must work
without it.

**E3. Why `least_conn` and not round-robin?**

A large upload keeps a connection open for a while; `least_conn` sends the next
request to the less busy node, which keeps latency more even than blind rotation.

---

## F. S3 and IAM

**F1. How do you get AWS credentials without putting keys in the code?**

`boto3.client("s3", region_name=...)` is created with no key arguments, so boto3
walks its default provider chain and, on EC2, fetches rotating temporary
credentials from the instance role via IMDSv2. `/api/ready` reports
`credential_source: instance-role` when the STS ARN contains `:assumed-role/`.
A test asserts no `aws_access_key_id` appears in the service module, and a
repository scan rejects real access-key identifiers.

**F2. Why is the bucket not public?**

Because access is granted per request through short-lived presigned URLs
(15 minutes). A public bucket would make every document world-readable forever and
would make the IAM policy pointless.

**F3. What exactly does your IAM policy allow?**

`ListBucket` and `GetBucketLocation` on this bucket; `PutObject`, `GetObject`,
`DeleteObject`, `AbortMultipartUpload`, `ListMultipartUploadParts` on
`documents/*` and `meta/*` only; plus an explicit deny of any `s3:*` over plain
HTTP. No `s3:*` allow, no wildcard resource, no access to any other bucket.

**F4. You uploaded a file — how do you know it is really there?**

`put_document` then `head_object`, and the stored `ContentLength` must equal the
byte count I measured from the request stream. On mismatch the object is deleted
and the request returns 503. Independently, `/api/admin/check/<id>` re-reads the
object from the bucket and reports `size_matches`.

**F5. Why store metadata in S3 and not in the database or memory?**

Memory would make node 2 appear to have lost documents uploaded through node 1 —
the exact failure the assignment tests for. A separate database would add a fourth
moving part for a two-field problem. `meta/<id>.json` is durable, shared, and
naturally consistent with the object it describes.

**F6. What breaks at scale in your storage design?**

`list_metadata` reads every JSON record on each listing, so listing cost grows
linearly with document count. At thousands of documents this should become an
index (DynamoDB) or S3 Inventory. Stated as a limitation rather than hidden.

---

## G. Multithreading

**G1. Where is the multithreading?**

Gunicorn runs one worker with 16 threads. Each S3 call releases the GIL while
waiting on the socket, so other threads keep serving during an upload. Shared state
is guarded: `NodeState` uses one `RLock`, the activity feed and the escalation
cooldown each have their own lock.

**G2. Why not one thread per request only, or async?**

Threads are what the assignment asks for and they keep the code synchronous and
readable. The workload is I/O-bound (S3, peer HTTP), so threads give real
parallelism here without an event loop rewrite.

**G3. Why exactly one worker?**

Election state is per process. Two workers would each hold their own `leader_id`
and the same container would answer "who leads?" differently on consecutive
requests — a cluster that only looks correct. Concurrency comes from threads;
redundancy comes from the second container.

**G4. How did you prove concurrency is real?**

`tests/test_concurrency.py` fires 8 simultaneous uploads through separate clients
and asserts 8 distinct document ids, 8 distinct object keys, 16 S3 objects, and
byte-for-byte content integrity. Another test runs uploads and deletes
concurrently and asserts no metadata is left without its object.

**G5. What race condition worried you most?**

The election/announcement race: `_escalate` is a synchronous HTTP call, so the
winner can announce `COORDINATOR` and settle the node *while* it is waiting for
`OK`. The caller then overwrote the settled state with `waiting` and reported a
pending election that had already completed. Fixed by only entering `waiting` if
the state is still `electing`. This was caught by the real cluster run, not by
unit tests, and there is now a regression test for it.

---

## H. Testing and honesty

**H1. What did you actually run?**

* The full pytest suite — every module green.
* `scripts/verify_cluster.py` — two real OS processes, real `SIGKILL`, 14/14
  checks passing.
* `python -m py_compile` over the Python sources.

**H2. What did you not run, and why?**

Docker build, container networking, Nginx runtime, live S3, IAM and EC2 — none of
those tools or credentials exist in the development environment. The files are
complete and reviewed, but I do not report them as verified. `docs/COMPLIANCE.md`
lists each one.

**H3. How do we know your tests are not just checking your own mocks?**

Only the S3 transport is replaced; routing, validation, rollback, election and
heartbeat logic are the production code. And the run that found the two real bugs
was the two-process verifier, which uses no mocks at all — a mocked suite had
passed while the nodes could not even see each other.

**H4. If I kill the leader right now, what exactly will happen?**

The follower's `heartbeat_age` grows past the failure timeout, it probes
`/api/node/status` once, gets nothing, logs `HEARTBEAT_TIMEOUT`, runs
`run_election`, gets no `OK` from anyone, becomes leader, increments the term and
announces `COORDINATOR`. Expect takeover in about
`FAILURE_TIMEOUT + one round trip`.

---

## I. Design decisions examiners like to challenge

| Challenge | Answer |
|---|---|
| "Two containers is not distributed." | Correct — that is why there is a protocol, independent failure, and shared state; §2 of the architecture doc maps each to code and evidence. |
| "Your metadata is just files." | Yes: immutable per-document JSON in S3, which makes it shared and durable without a fourth service. The trade-off is listing cost, documented. |
| "Bully is obsolete." | It is, for real systems. It is the right teaching vehicle here because the message flow is explicit and testable; a quorum protocol would hide the same lessons behind a library. |
| "Your UI could fake the numbers." | Every value comes from `/api/*`; the header `X-Served-By` and `/api/admin/check` exist so a claim can be verified independently of the page. |
| "You did not test on AWS." | Correct, and it is stated in three places rather than implied once. |