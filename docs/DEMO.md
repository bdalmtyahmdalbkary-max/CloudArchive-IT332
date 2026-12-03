# CloudArchive — Demonstration Script (historical snapshot)

> **Superseded by `DEMO_GUIDE.md`** at the repository root, which is the script to
> use on the day: it adds the official `POST /upload` step, a timing plan, and a
> no-AWS fallback path. This longer version is kept as background reading.

A 10–12 minute demonstration with no dead air and no unproven claim. Every step
names what the audience should see, and what to say if a step fails.

Two setups are possible. Use **Option A** if AWS is available; otherwise **Option B**
is a complete demonstration of the distributed behaviour (only the storage layer
is stood in for, and you must say so).

---

## Before the camera

**Option A — full stack on EC2**

```bash
docker compose up -d --build
docker compose --profile bonus up -d
docker compose ps                     # both healthy, nginx up
curl -s localhost:8000/api/ready | python3 -m json.tool
```

**Option B — two local processes, no Docker**

```bash
./scripts/start.sh
# node 1 -> http://127.0.0.1:8000, node 2 -> http://127.0.0.1:8001
```

Prepare three tabs: `:8000`, `:8001/monitoring`, and a terminal.
Keep `./scripts/verify_cluster.py` ready in a second terminal as a backup proof.

> Say this once at the start with Option B: *"The two application nodes are real
> and independent; the object store is replaced by an in-memory double because
> this machine has no AWS credentials. The election, heartbeat and failover code
> is the production code."*

---

## Step 1 — Show the cluster is real (60 s)

Open `http://<host>:8000/monitoring`.

**Say:** *"Two nodes, priorities 10 and 20. Node 2 leads because the Bully
algorithm gives the highest priority the coordinator role. Both show the same
term, which means they agree on the current round."*

Point at:
* the two node cards, both `reachable`;
* `leader_id: 2`, `term: n`;
* `watchdog_running: true` — the heartbeat supervisor is alive;
* the coordination log, newest first.

**If the leader is node 1:** restart node 2 and wait two seconds; node 2 must take
over. That is also a valid demonstration — say that the higher priority wins.

---

## Step 2 — Prove the heartbeat is real (60 s)

Still on the monitoring page, watch `heartbeat_age_seconds` for the follower.

**Say:** *"This number resets every two seconds. It is not a static field: it is
computed from the last heartbeat this process actually received."*

Switch to node 2, note the same page shows node 1 as a peer. Then open
`/api/node/status` in a tab and refresh twice — the counter increases.

---

## Step 3 — Kill the leader (90 s)

In the terminal:

**Option A:** `docker kill cloudarchive-node2`
**Option B:** `pkill -f "NODE_ID=2"` is unreliable; instead find the pid printed by
`start.sh` and `kill -9 <pid>`.

Immediately refresh the monitoring page on node 1.

**Say:** *"For three seconds nothing happens — that is the failure timeout, and it
is deliberate: one lost packet must not trigger an election. After the timeout,
node 1 stops waiting, confirms that node 2 is really gone, and starts a contest."*

Watch:
* `election_state` goes `electing` → `waiting` → `stable`;
* `leader_id` becomes `1`;
* `term` increases;
* the log shows `HEARTBEAT_TIMEOUT` → `ELECTION` → `COORDINATOR`.

**Expected time to takeover:** about `FAILURE_TIMEOUT + one round trip`
(3–4 s with the demo timings, 6–8 s with the defaults).

---

## Step 4 — Show the archive survived (45 s)

Refresh the documents page on node 1.

**Say:** *"The document list is unchanged. That is the point of storing metadata in
S3 instead of in the process: the coordinator died, the data did not."*

Open a document detail page and click **Open**. The presigned link still works.

---

## Step 5 — Bring the leader back (60 s)

**Option A:** `docker compose up -d node2`
**Option B:** `./scripts/start.sh` again, or restart only node 2.

**Say:** *"Node 2 comes back with the higher priority, so it should lead. Watch the
term: it does not fight over the current term, it starts a new one. Node 1
accepts it because the term is newer. That is how a restart cannot silently steal
or fork leadership."*

Watch `leader_id` return to `2` with `term` one higher than node 1's.

---

## Step 6 — Upload and prove it is stored (90 s)

On the dashboard, upload any PDF or TXT with a name and category.

**Say:** *"The upload is reported as successful only after the stored object's byte
count has been read back from S3 and matched. If the sizes disagree the object is
deleted and the request fails."*

Then, with Option A:

```bash
ID=<the id shown in the upload result>
aws s3 ls "s3://$BUCKET/documents/$ID/"
curl -s -H "X-Admin-Token: $ADMIN_TOKEN" \
  http://<host>:8001/api/admin/check/$ID | python3 -m json.tool
```

**Say:** *"This second call re-reads the object from the bucket and compares it
with the metadata record — the size_matches field is the proof, not my word."*

Then open the same document on the **other** node: it is there.

---

## Step 7 — Show multithreading (45 s)

Upload three files at once by dropping them together.

**Say:** *"Each upload is handled by a different thread in a single worker. One
worker, not several, because the election state lives in the process: two workers
would each have their own leader and the container would contradict itself."*

Mention the automated proof: 8 parallel uploads produce 8 distinct keys and no
loss.

---

## Step 8 — Load balancing (bonus, 45 s, Option A only)

```bash
for i in 1 2 3 4 5 6; do curl -sI http://<host>/api/health | grep -i x-served-by; done
```

**Say:** *"The header alternates, so the proxy is really spreading requests. This is
load balancing — traffic distribution. It is not the election: the election
decides coordination, Nginx decides which node serves a request. Both nodes are
always live."*

Also show the block:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://<host>/internal/heartbeat
# 403: inter-node traffic is unreachable through the proxy
```

---

## Step 9 — If asked "what is not proven?" (30 s) — do this proactively

Open `docs/COMPLIANCE.md` and read the two right-hand columns.

**Say:** *"Docker build, Nginx runtime, live S3 and the IAM role were not executed in
the development environment. The configuration is complete and reviewed, but I am
not claiming execution. What I did execute is the test suite and the two-process
cluster verification."*

Then run it:

```bash
python scripts/verify_cluster.py
```

Read the `PASS` lines aloud. This converts a weakness into evidence of rigour.

---

## Failure plays

| If this happens | Say and do |
|---|---|
| Takeover takes longer than 8 s | "The failure timeout is 6 s plus the probe; let me show the log." Do not restart anything. |
| Both nodes claim leadership | Show `term` and `priority`; explain the two-node quorum limitation from `docs/ARCHITECTURE.md` §9 — this is documented, not a surprise. |
| Upload returns 503 `no_credentials` | "Storage credentials are not available on this machine; the API is reporting that honestly with a classified reason." Show `/api/ready`. |
| Upload returns 403 `access_denied` | "The role cannot write to this bucket" — a policy problem, and the API says so instead of pretending. |
| Nginx alternates only once | "One node may be unhealthy" — check `docker compose ps`. |
| Page shows zeros | The bucket is genuinely empty; run `POST /api/admin/seed` or upload a file. |

---

## Cleanup after the demo

```bash
docker compose down --remove-orphans      # Option A
pkill -f "python3 run.py"                 # Option B
./scripts/cleanup.sh --dry-run            # review AWS teardown
```

Never run `cleanup.sh` without reviewing the dry run first.