#!/usr/bin/env python3
"""Prove the distributed behaviour with two REAL operating-system processes.

Docker is not required for this check. The script starts ``run.py`` twice, on
ports 8101 (node 1, priority 10) and 8102 (node 2, priority 20), and then
asserts behaviour over HTTP:

  1. both nodes answer liveness probes;
  2. each node sees two active members;
  3. the higher-priority node wins the Bully contest;
  4. both nodes agree on the same coordinator and term;
  5. a manual election is idempotent (it does not flip the leader);
  6. SIGKILL on the leader is detected by heartbeat;
  7. the survivor promotes itself and increments the term;
  8. the failure is written to the coordination log;
  9. the killed node rejoins without breaking the cluster;
 10. the returning higher-priority node takes over through a NEW term;
 11. the old leader accepts that hand-over (no split brain left behind).

Run it with an interpreter that has Flask and requests installed:

    python scripts/verify_cluster.py

Exit code is 0 only when every check passes. Each line states what was
actually observed, so the output can be quoted in a report.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
NODE1_PORT = 8101
NODE2_PORT = 8102
TOKEN = "local-cluster-verification-token-0123456789abcdef"
HTTP_TIMEOUT = 2.0

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name}: {detail}", flush=True)


def fail(name: str, detail: str) -> None:
    record(name, False, detail)


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.4)
        return probe.connect_ex(("127.0.0.1", port)) != 0


def node_env(node: str) -> dict[str, str]:
    """Environment for one node. Priorities mirror docker-compose.yml."""
    if node == "1":
        node_id, priority = "1", 10
        peer_port, peer_priority = NODE2_PORT, 20
        port = NODE1_PORT
    else:
        node_id, priority = "2", 20
        peer_port, peer_priority = NODE1_PORT, 10
        port = NODE2_PORT

    peer_url = f"http://127.0.0.1:{peer_port}"
    env = os.environ.copy()
    env.update(
        {
            "ENVIRONMENT": "development",
            "NODE_ID": node_id,
            "NODE_PRIORITY": str(priority),
            "NODE_PORT": str(port),
            "PEERS": peer_url,
            "PEER_PRIORITIES": f"{peer_url}={peer_priority}",
            "INTERNAL_TOKEN": TOKEN,
            # Short timings keep the whole verification under a minute.
            "HEARTBEAT_INTERVAL_SECONDS": "1",
            "FAILURE_TIMEOUT_SECONDS": "3",
            "ELECTION_TIMEOUT_SECONDS": "4",
            # A syntactically valid bucket name; no AWS call is made by the
            # endpoints used here, so no credentials are needed.
            "S3_BUCKET": "cloudarchive-local-verification",
        }
    )
    env.pop("WERKZEUG_RUN_MAIN", None)
    return env


def spawn(node: str, log_dir: Path) -> subprocess.Popen:
    log_path = log_dir / f"node{node}.log"
    handle = open(log_path, "w", encoding="utf-8")  # noqa: SIM115 - kept for the process life
    process = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "run.py"],
        cwd=str(ROOT),
        env=node_env(node),
        stdout=handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,  # own process group, so SIGKILL is precise
    )
    process._log_handle = handle  # noqa: SLF001 - keep the fd alive
    return process


def kill(process: subprocess.Popen) -> None:
    """Hard kill: no cleanup handlers may run, like a real crash."""
    if process.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def get(port: int, path: str) -> dict | None:
    try:
        response = requests.get(f"http://127.0.0.1:{port}{path}", timeout=HTTP_TIMEOUT)
        if response.status_code >= 400:
            return None
        return response.json()
    except (requests.RequestException, ValueError):
        return None


def wait_for(port: int, path: str, predicate, timeout: float = 40.0, interval: float = 0.3):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        payload = get(port, path)
        last = payload
        if payload and predicate(payload):
            return payload
        time.sleep(interval)
    return last


def wait_health(port: int, timeout: float = 40.0) -> dict | None:
    return wait_for(port, "/api/health", lambda payload: payload.get("status") == "ok", timeout)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the CloudArchive cluster for real.")
    parser.add_argument("--keep-logs", action="store_true", help="print log paths and keep them")
    args = parser.parse_args()

    print("CloudArchive cluster verification (two independent OS processes)\n")

    for port in (NODE1_PORT, NODE2_PORT):
        if not port_is_free(port):
            fail("ports_available", f"port {port} is already in use; stop it first")
            return 1
    record("ports_available", True, f"{NODE1_PORT} and {NODE2_PORT} are free")

    log_dir = Path(tempfile.mkdtemp(prefix="cloudarchive-cluster-"))
    node1 = node2 = None

    try:
        # -- boot ---------------------------------------------------------
        node1 = spawn("1", log_dir)
        health1 = wait_health(NODE1_PORT)
        if not health1:
            fail("node1_boots", f"no liveness response on {NODE1_PORT}")
            return 1
        record("node1_boots", True, f"node {health1['node_id']} answering on {NODE1_PORT}")

        node2 = spawn("2", log_dir)
        health2 = wait_health(NODE2_PORT)
        if not health2:
            fail("node2_boots", f"no liveness response on {NODE2_PORT}")
            return 1
        record("node2_boots", True, f"node {health2['node_id']} answering on {NODE2_PORT}")

        # -- membership ---------------------------------------------------
        cluster = wait_for(
            NODE1_PORT, "/api/cluster/status", lambda payload: payload.get("active_nodes") == 2
        )
        if not cluster or cluster.get("active_nodes") != 2:
            fail("membership", f"node 1 sees {cluster and cluster.get('active_nodes')} active nodes")
            return 1
        record("membership", True, "node 1 sees 2/2 active nodes")

        # -- election -----------------------------------------------------
        leader = wait_for(
            NODE2_PORT, "/api/leader", lambda payload: payload.get("is_local_node") is True
        )
        if not leader or not leader.get("is_local_node"):
            fail("highest_priority_wins", f"node 2 is not leader: {leader}")
            return 1
        record(
            "highest_priority_wins",
            True,
            f"node 2 (priority 20) is coordinator for term {leader['term']}",
        )

        agreement = wait_for(
            NODE1_PORT,
            "/api/leader",
            lambda payload: payload.get("leader_id") == leader["leader_id"],
        )
        if not agreement or agreement.get("leader_id") != leader["leader_id"]:
            fail("mutual_agreement", f"node 1 reports leader {agreement}")
            return 1
        record(
            "mutual_agreement",
            True,
            f"both nodes report leader {leader['leader_id']} (term {agreement['term']})",
        )

        # -- manual election is idempotent --------------------------------
        try:
            response = requests.post(
                f"http://127.0.0.1:{NODE1_PORT}/api/election/start",
                # Operator route: the admin token is required, and in this
                # verification environment it falls back to INTERNAL_TOKEN.
                headers={"X-Admin-Token": TOKEN},
                timeout=10,
            )
            body = response.json()
        except (requests.RequestException, ValueError) as exc:
            fail("manual_election", f"request failed: {exc}")
        else:
            if response.status_code == 200 and body.get("leader_id") == leader["leader_id"]:
                record(
                    "manual_election",
                    True,
                    f"re-ran the contest; leader stayed {body['leader_id']} at term {body['term']}",
                )
            else:
                fail("manual_election", f"status={response.status_code} body={body}")

        # -- crash the coordinator ----------------------------------------
        term_before = agreement["term"]
        kill(node2)
        record("leader_killed", True, "SIGKILL sent to node 2 (no graceful shutdown)")

        promoted = wait_for(
            NODE1_PORT,
            "/api/leader",
            lambda payload: payload.get("is_local_node") is True,
            timeout=25,
        )
        if not promoted or not promoted.get("is_local_node"):
            fail("survivor_promoted", f"node 1 did not take over: {promoted}")
            return 1
        record(
            "survivor_promoted",
            True,
            f"node 1 became coordinator for term {promoted['term']} "
            f"(was {term_before}) after heartbeat timeout",
        )

        if promoted["term"] > term_before:
            record(
                "term_advanced",
                True,
                f"term moved {term_before} -> {promoted['term']}, so stale frames are rejected",
            )
        else:
            fail("term_advanced", f"term did not increase ({term_before})")

        messages = get(NODE1_PORT, "/api/messages?limit=40") or {}
        kinds = {entry.get("kind") for entry in messages.get("messages", [])}
        missing = {"ELECTION", "COORDINATOR", "HEARTBEAT_TIMEOUT"} - kinds
        if missing:
            fail("coordination_log", f"missing message kinds: {sorted(missing)}")
        else:
            record(
                "coordination_log",
                True,
                "log contains ELECTION, COORDINATOR and HEARTBEAT_TIMEOUT frames",
            )

        # -- the killed node rejoins --------------------------------------
        node2 = spawn("2", log_dir)
        if not wait_health(NODE2_PORT, timeout=40):
            fail("node2_rejoins", "restarted node 2 never became healthy")
            return 1
        rejoined = wait_for(
            NODE1_PORT, "/api/cluster/status", lambda payload: payload.get("active_nodes") == 2
        )
        if not rejoined or rejoined.get("active_nodes") != 2:
            fail("node2_rejoins", "node 1 still sees a single member")
            return 1
        record("node2_rejoins", True, "both nodes healthy and visible again")

        # -- legitimate hand-over through a new term ----------------------
        takeover = wait_for(
            NODE2_PORT,
            "/api/leader",
            lambda payload: payload.get("is_local_node") is True and payload.get("term", 0) > promoted["term"],
            timeout=25,
        )
        if not takeover or not takeover.get("is_local_node"):
            fail("legitimate_takeover", f"node 2 did not resume coordination: {takeover}")
            return 1
        record(
            "legitimate_takeover",
            True,
            f"node 2 (priority 20) resumed leadership at the higher term {takeover['term']}",
        )

        final = wait_for(
            NODE1_PORT,
            "/api/leader",
            lambda payload: payload.get("leader_id") == takeover["leader_id"],
            timeout=15,
        )
        if final and final.get("leader_id") == takeover["leader_id"]:
            record(
                "handover_accepted",
                True,
                f"node 1 accepted leader {final['leader_id']} at term {final['term']} "
                "(incumbent yielded to a newer term, not to a stale claim)",
            )
        else:
            fail("handover_accepted", f"node 1 still reports {final}")

    finally:
        for process in (node1, node2):
            if process is not None:
                kill(process)
        if args.keep_logs:
            print(f"\nLogs kept in: {log_dir}")

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n{passed}/{total} checks passed")
    if passed != total:
        print("Verification FAILED — see the line(s) marked FAIL above.")
        return 1
    print("Verification PASSED: election, heartbeat failure detection and recovery")
    print("all behaved as specified with two real processes.")
    print(json.dumps({"passed": passed, "total": total}))
    return 0


if __name__ == "__main__":
    sys.exit(main())