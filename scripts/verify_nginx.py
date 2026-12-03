#!/usr/bin/env python3
"""Prove the Nginx load balancer works: real Nginx, two real app processes.

Docker is not required. The script:

  1. starts a local S3-compatible server and creates the bucket;
  2. starts two Flask nodes (8301 = node 1, 8302 = node 2) as separate OS
     processes, with the same S3 bucket so the archive is shared;
  3. renders ``nginx/nginx.conf`` into a temporary prefix, replacing the Docker
     hostnames ``node1``/``node2`` with the loopback ports;
  4. runs the real ``nginx`` binary and talks to it on port 8091;
  5. asserts traffic is distributed across both nodes;
  6. asserts ``/internal/*`` is refused by the proxy (403);
  7. uploads through the proxy and proves the object landed in S3;
  8. kills one node and asserts the proxy keeps serving from the survivor;
  9. restarts the killed node and asserts it rejoins the rotation.

Exit code 0 only when every check passes.

Usage:  python scripts/verify_nginx.py [--keep-config]
"""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import boto3
import requests
from botocore.client import Config as BotoConfig

ROOT = Path(__file__).resolve().parents[1]
S3_PORT = 5011
NODE1_PORT = 8301
NODE2_PORT = 8302
LB_PORT = 8091
BUCKET = "cloudarchive-lb-verify"
TOKEN = "lb-verification-token-0123456789abcdefgh"
AWS_KEYS = {"aws_access_key_id": "testing", "aws_secret_access_key": "testing"}
PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}", flush=True)


def wait_for_port(port: int, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


def free_port(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(("127.0.0.1", port)) != 0


def node_env(node: str) -> dict:
    if node == "1":
        node_id, priority, port, peer_port, peer_priority = "1", 10, NODE1_PORT, NODE2_PORT, 20
    else:
        node_id, priority, port, peer_port, peer_priority = "2", 20, NODE2_PORT, NODE1_PORT, 10

    peer = f"http://127.0.0.1:{peer_port}"
    env = os.environ.copy()
    env.update(
        {
            "ENVIRONMENT": "development",
            "NODE_ID": node_id,
            "NODE_PRIORITY": str(priority),
            "NODE_PORT": str(port),
            "PEERS": peer,
            "PEER_PRIORITIES": f"{peer}={peer_priority}",
            "S3_BUCKET": BUCKET,
            "AWS_REGION": "us-east-1",
            "S3_ENDPOINT_URL": f"http://127.0.0.1:{S3_PORT}",
            "INTERNAL_TOKEN": TOKEN,
            "HEARTBEAT_INTERVAL_SECONDS": "1",
            "FAILURE_TIMEOUT_SECONDS": "3",
            "ELECTION_TIMEOUT_SECONDS": "4",
            "AWS_ACCESS_KEY_ID": AWS_KEYS["aws_access_key_id"],
            "AWS_SECRET_ACCESS_KEY": AWS_KEYS["aws_secret_access_key"],
        }
    )
    env.pop("WERKZEUG_RUN_MAIN", None)
    return env


def spawn_node(node: str, logs: Path) -> subprocess.Popen:
    handle = open(logs / f"node{node}.log", "w", encoding="utf-8")  # noqa: SIM115
    process = subprocess.Popen(
        [sys.executable, "run.py"],
        cwd=str(ROOT),
        env=node_env(node),
        stdout=handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    process._log_handle = handle  # noqa: SLF001 - keep the file descriptor alive
    return process


def render_config(prefix: Path) -> Path:
    """Rewrite the shipped config for loopback ports and a temp prefix.

    Two edits are environment-specific rather than behavioural:

    * hostnames and the listen port are mapped to loopback ports so the real
      ``nginx`` binary can run outside Docker;
    * ``user`` is pinned to the invoking account. The base image in the shipped
      config runs as root and hands worker processes to ``nginx``; outside that
      image the account does not exist, and ``nginx -t`` fails while trying to
      chown its temp directories to it.
    """
    raw = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    # ``user`` accepts an account name, not a numeric uid (nginx calls getpwnam).
    runner = ""
    if hasattr(os, "getuid"):
        import pwd

        try:
            runner = f"user {pwd.getpwuid(os.getuid()).pw_name};\n"
        except KeyError:
            runner = ""
    rendered = (
        raw.replace("server node1:5000", f"server 127.0.0.1:{NODE1_PORT}")
        .replace("server node2:5000", f"server 127.0.0.1:{NODE2_PORT}")
        .replace("listen 80;", f"listen {LB_PORT};")
        .replace("/var/log/nginx/access.log", str(prefix / "logs" / "access.log"))
        .replace("/var/log/nginx/error.log", str(prefix / "logs" / "error.log"))
        .replace(
            "worker_processes auto;",
            "worker_processes 1;\n"
            f"{runner}"
            f"pid {prefix}/nginx.pid;\n"
            f"error_log {prefix}/logs/error.log warn;",
        )
        # Keep every temporary file inside the sandboxed prefix.
        .replace(
            "sendfile        on;",
            "sendfile        on;\n"
            f"    client_body_temp_path {prefix}/body;\n"
            f"    proxy_temp_path {prefix}/proxy;\n"
            f"    fastcgi_temp_path {prefix}/fastcgi;\n"
            f"    uwsgi_temp_path {prefix}/uwsgi;\n"
            f"    scgi_temp_path {prefix}/scgi;",
        )
    )
    # The include path only exists in the official image; use the local one.
    if not Path("/etc/nginx/mime.types").exists():
        rendered = rendered.replace("include       /etc/nginx/mime.types;", "")
    target = prefix / "nginx.conf"
    target.write_text(rendered, encoding="utf-8")
    return target


def main() -> int:
    keep = "--keep-config" in sys.argv
    print("CloudArchive Nginx load-balancing verification\n")

    for port in (S3_PORT, NODE1_PORT, NODE2_PORT, LB_PORT):
        if not free_port(port):
            record("ports_free", False, f"port {port} is already in use")
            return 1

    prefix = Path(tempfile.mkdtemp(prefix="cloudarchive-nginx-"))
    for sub in ("logs", "body", "proxy", "fastcgi", "uwsgi", "scgi"):
        (prefix / sub).mkdir(parents=True, exist_ok=True)

    s3_server = subprocess.Popen(
        [sys.executable, "-m", "moto.server", "-p", str(S3_PORT), "-H", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    node1 = node2 = None
    nginx = None
    try:
        if not wait_for_port(S3_PORT):
            record("s3_server", False, "local S3 API did not start")
            return 1
        client = boto3.client(
            "s3",
            endpoint_url=f"http://127.0.0.1:{S3_PORT}",
            region_name="us-east-1",
            config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
            **AWS_KEYS,
        )
        client.create_bucket(Bucket=BUCKET)
        record("s3_bucket", True, f"bucket '{BUCKET}' ready")

        node1 = spawn_node("1", prefix)
        node2 = spawn_node("2", prefix)
        if not (wait_for_port(NODE1_PORT) and wait_for_port(NODE2_PORT)):
            record("nodes_boot", False, "one of the nodes did not start")
            return 1
        record("nodes_boot", True, f"node 1 on :{NODE1_PORT}, node 2 on :{NODE2_PORT}")

        config = render_config(prefix)
        test = subprocess.run(
            ["nginx", "-t", "-p", str(prefix) + "/", "-c", str(config)],
            capture_output=True,
            text=True,
            check=False,
        )
        record(
            "nginx_config_valid",
            test.returncode == 0,
            (test.stderr or test.stdout).strip().splitlines()[-1] if (test.stderr or test.stdout) else "",
        )
        if test.returncode != 0:
            print(test.stderr)
            return 1

        nginx = subprocess.Popen(
            ["nginx", "-p", str(prefix) + "/", "-c", str(config), "-g", "daemon off;"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
            text=True,
        )
        if not wait_for_port(LB_PORT):
            record("nginx_running", False, "proxy did not accept connections")
            return 1
        record("nginx_running", True, f"reverse proxy listening on :{LB_PORT}")

        base = f"http://127.0.0.1:{LB_PORT}"

        # --- 1. distribution ------------------------------------------------
        served_by: Counter[str] = Counter()
        statuses = []
        for _ in range(12):
            response = requests.get(f"{base}/api/health", timeout=10)
            statuses.append(response.status_code)
            served_by[response.headers.get("X-Served-By", "?")] += 1
        record(
            "proxy_forwards",
            all(status == 200 for status in statuses),
            f"12 requests -> statuses {sorted(set(statuses))}",
        )
        record(
            "load_is_distributed",
            len(served_by) == 2,
            f"X-Served-By distribution {dict(served_by)}",
        )

        # --- 2. internal surface must be blocked ---------------------------
        blocked = requests.post(
            f"{base}/internal/heartbeat",
            json={"term": 1, "leader_id": "1", "priority": 10},
            timeout=10,
        )
        record(
            "internal_blocked",
            blocked.status_code == 403,
            f"POST /internal/heartbeat via proxy -> {blocked.status_code}",
        )

        # --- 3. upload through the load balancer ---------------------------
        upload = requests.post(
            f"{base}/upload",
            files={"file": ("lb-report.pdf", io.BytesIO(PDF), "application/pdf")},
            data={"name": "Through Nginx", "category": "Reports"},
            timeout=30,
        )
        body = upload.json() if upload.content else {}
        record(
            "upload_via_proxy",
            upload.status_code == 200 and body.get("url_available"),
            f"POST /upload via proxy -> {upload.status_code}, served by "
            f"{upload.headers.get('X-Served-By')}",
        )
        key = body.get("document", {}).get("object_key", "")
        head = client.head_object(Bucket=BUCKET, Key=key) if key else {"ContentLength": -1}
        record(
            "uploaded_object_in_s3",
            head["ContentLength"] == len(PDF),
            f"independent head_object {key} -> {head['ContentLength']} bytes",
        )

        # --- 4. the archive is shared by both nodes ------------------------
        node1_view = requests.get(f"http://127.0.0.1:{NODE1_PORT}/api/documents", timeout=10).json()
        node2_view = requests.get(f"http://127.0.0.1:{NODE2_PORT}/api/documents", timeout=10).json()
        record(
            "shared_archive",
            node1_view.get("count") == 1 and node2_view.get("count") == 1,
            f"node1 count={node1_view.get('count')}, node2 count={node2_view.get('count')}",
        )

        # --- 5. kill the leader, service must continue ---------------------
        leader = requests.get(f"{base}/api/leader", timeout=10).json()
        leader_id = str(leader.get("leader_id"))
        victim = node2 if leader_id == "2" else node1
        killed_id = "2" if leader_id == "2" else "1"
        os.killpg(os.getpgid(victim.pid), signal.SIGKILL)
        victim.wait(timeout=15)
        record("leader_killed", True, f"SIGKILL on node {killed_id} (the leader)")

        survived = []
        for _ in range(20):
            try:
                response = requests.get(f"{base}/api/health", timeout=5)
                survived.append((response.status_code, response.headers.get("X-Served-By")))
            except requests.RequestException:
                survived.append((0, "?"))
            time.sleep(0.4)

        ok_after = sum(1 for status, _ in survived if status == 200)
        record(
            "proxy_survives_node_loss",
            ok_after >= 15,
            f"{ok_after}/20 requests succeeded through the proxy after the leader died",
        )
        record(
            "traffic_shifted_to_survivor",
            {node for _, node in survived if node != "?"} == {"1" if killed_id == "2" else "2"},
            f"surviving node ids observed: {sorted({node for _, node in survived if node != '?'})}",
        )

        failover = requests.get(f"{base}/api/leader", timeout=10).json()
        record(
            "leadership_transferred",
            str(failover.get("leader_id")) != killed_id and failover.get("leader_id") is not None,
            f"leader is now {failover.get('leader_id')} (term {failover.get('term')})",
        )

        upload_after = requests.post(
            f"{base}/upload",
            files={"file": ("after-failover.pdf", io.BytesIO(PDF), "application/pdf")},
            timeout=30,
        )
        record(
            "upload_works_after_failover",
            upload_after.status_code == 200,
            f"POST /upload after failover -> {upload_after.status_code}",
        )

        # --- 6. bring the node back ---------------------------------------
        revived = spawn_node(killed_id, prefix)
        if killed_id == "2":
            node2 = revived
        else:
            node1 = revived
        back = wait_for_port(NODE2_PORT if killed_id == "2" else NODE1_PORT, timeout=30)
        record("node_restarted", back, f"node {killed_id} accepting connections again")

        # Nginx marks a failed upstream down for ``fail_timeout`` (10s in the
        # shipped config). Until that window closes it will not route to the
        # restarted node, so the rotation check must wait for it - this is
        # correct proxy behaviour, not a defect. The port identifies the node
        # because both upstreams live on loopback in this harness.
        revived_port = NODE2_PORT if killed_id == "2" else NODE1_PORT
        revived_id = killed_id
        deadline = time.time() + 30
        rejoined_early = False
        while time.time() < deadline:
            if requests.get(f"http://127.0.0.1:{revived_port}/api/health", timeout=5).status_code != 200:
                time.sleep(0.5)
                continue
            try:
                probe = requests.get(f"{base}/api/health", timeout=5)
                if f":{revived_port}" in probe.headers.get("X-Upstream-Addr", ""):
                    rejoined_early = True
                    break
            except requests.RequestException:
                pass
            time.sleep(0.5)
        record(
            "node_back_in_upstream",
            rejoined_early,
            f"proxy routed to the restarted node {revived_id} after the fail_timeout window",
        )

        distribution: Counter[str] = Counter()
        for _ in range(12):
            try:
                response = requests.get(f"{base}/api/health", timeout=5)
                if response.status_code == 200:
                    distribution[response.headers.get("X-Served-By", "?")] += 1
            except requests.RequestException:
                pass
            time.sleep(0.2)
        record(
            "node_rejoins_rotation",
            len(distribution) == 2,
            f"after restart X-Served-By distribution {dict(distribution)}",
        )

    finally:
        if nginx and nginx.poll() is None:
            nginx.terminate()
            try:
                nginx.wait(timeout=10)
            except subprocess.TimeoutExpired:
                nginx.kill()
        for process in (node1, node2, s3_server):
            if process and process.poll() is None:
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
        if keep:
            print(f"\nRendered config kept in {prefix}")
        else:
            shutil.rmtree(prefix, ignore_errors=True)

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n{passed}/{total} checks passed")
    if passed == total:
        print(
            "Verification PASSED: Nginx distributed traffic across both nodes, refused "
            "/internal/*, kept serving when the leader was killed, and the restarted node "
            "rejoined the rotation."
        )
        return 0
    print("Verification FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())