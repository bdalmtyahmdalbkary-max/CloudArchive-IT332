#!/usr/bin/env python3
"""Static + runtime validation of the deployment artefacts.

``docker build`` cannot run in every environment (no daemon). This script still
verifies everything that can be proven without one, so the delivery does not rest
on an unexecuted claim:

  1. Dockerfile: base image, non-root user, port, no embedded credentials, the
     0.0.0.0 binding, a health check, and a single Gunicorn worker;
  2. .dockerignore: secrets and local state are excluded from the image;
  3. docker-compose.yml: both nodes + the proxy, the documented port mappings,
     per-node identity/priority, required environment, shared network;
  4. nginx/nginx.conf: parsed by the real ``nginx -t`` binary;
  5. IAM policy: valid JSON, least privilege (no ``*`` action, no
     AdministratorAccess), bucket/object ARNs separated;
  6. the application: configuration refuses to boot in production with a
     placeholder token or a local S3 override.

What this does NOT prove: that the image builds, that containers start, or that
AWS accepts the policy. Those need Docker and an AWS account and are reported as
NOT TESTED in FINAL_AUDIT_REPORT.md.

Usage:  python scripts/validate_deployment.py
Exit code 0 only when every check passes.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}", flush=True)


# --- 1. Dockerfile --------------------------------------------------------


def check_dockerfile() -> None:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    # Comments explain the design; strip them so a comment cannot satisfy a check.
    code = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("#")
    )

    base = re.search(r"^FROM\s+(\S+)", code, re.MULTILINE)
    record(
        "dockerfile_base_image",
        bool(base and base.group(1).startswith("python:3.")),
        f"FROM {base.group(1) if base else 'missing'}",
    )

    record(
        "dockerfile_installs_requirements",
        "pip install" in code and "requirements.txt" in code,
        "requirements.txt installed during build",
    )

    record(
        "dockerfile_workdir",
        bool(re.search(r"^WORKDIR\s+/\S+", code, re.MULTILINE)),
        "an absolute WORKDIR is set",
    )

    record(
        "dockerfile_non_root",
        bool(re.search(r"^USER\s+(?!root)", code, re.MULTILINE)),
        "runs as a non-root user",
    )

    record("dockerfile_exposes_5000", "EXPOSE 5000" in code, "EXPOSE 5000")

    # Credentials must never be baked into the image.
    leaks = [
        token
        for token in ("aws_access_key_id", "aws_secret_access_key", "AWS_SECRET", "AKIA")
        if token.lower() in code.lower()
    ]
    record(
        "dockerfile_no_aws_keys",
        not leaks,
        "no AWS credential identifiers found" if not leaks else f"found {leaks}",
    )

    record(
        "dockerfile_binds_all_interfaces",
        "0.0.0.0" in code,
        "the server binds 0.0.0.0 so the port mapping works",
    )

    record(
        "dockerfile_single_worker",
        "--workers 1" in code,
        "one Gunicorn worker (election state is per-process); threads provide concurrency",
    )

    threads = re.search(r"--threads\s+\$?\{?(\w+)", code)
    record(
        "dockerfile_threads_set",
        bool(threads),
        f"threads configured ({threads.group(0) if threads else 'missing'})",
    )

    record("dockerfile_healthcheck", "HEALTHCHECK" in code, "container health check defined")

    # The health check must hit a route that really exists.
    health_path = re.search(r"HEALTHCHECK[\s\S]*?http://127\.0\.0\.1:\d+(/[^\s|]*)", code)
    record(
        "dockerfile_healthcheck_target",
        bool(health_path and health_path.group(1) == "/api/health"),
        f"probes {health_path.group(1) if health_path else 'unknown'}",
    )


def check_dockerignore() -> None:
    text = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    entries = {line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")}
    record(
        "dockerignore_excludes_secrets",
        any(entry in {".env", ".env.*"} for entry in entries),
        "local .env files are not copied into the image",
    )
    record(
        "dockerignore_excludes_venv",
        ".venv" in entries,
        "the local virtualenv is excluded",
    )


# --- 2. docker-compose ----------------------------------------------------


def check_compose() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose.get("services", {})

    record(
        "compose_services",
        {"node1", "node2", "nginx"} <= set(services),
        f"services: {sorted(services)}",
    )

    expected_ports = {"node1": "8000:5000", "node2": "8001:5000"}
    ports_ok = all(
        expected_ports[name] in services[name].get("ports", []) for name in expected_ports
    )
    record(
        "compose_port_mapping",
        ports_ok,
        "node1 8000:5000, node2 8001:5000 (host:container)",
    )

    identities = {}
    for name in ("node1", "node2"):
        env = services[name]["environment"]
        identities[name] = (str(env.get("NODE_ID")), str(env.get("NODE_PRIORITY")))
    record(
        "compose_node_identity",
        identities["node1"] == ("1", "10") and identities["node2"] == ("2", "20"),
        f"node1={identities['node1']} node2={identities['node2']}",
    )

    priorities_ok = True
    for name, peer in (("node1", "node2"), ("node2", "node1")):
        env = services[name]["environment"]
        peers = str(env.get("PEERS", ""))
        peer_map = str(env.get("PEER_PRIORITIES", ""))
        if f"{peer}:5000" not in peers or "=" not in peer_map:
            priorities_ok = False
    record(
        "compose_bully_priorities",
        priorities_ok,
        "each node is told the other's priority, so the Bully comparison can work",
    )

    required = all(
        "S3_BUCKET" in services[name]["environment"]
        and "INTERNAL_TOKEN" in services[name]["environment"]
        for name in ("node1", "node2")
    )
    record(
        "compose_requires_secrets_from_env",
        required and "${S3_BUCKET" in (ROOT / "docker-compose.yml").read_text(encoding="utf-8"),
        "bucket and internal token come from the environment, never from the file",
    )

    hardcoded_bucket = re.search(r"S3_BUCKET:\s*[a-z0-9][a-z0-9.-]{5,}\s*$", (ROOT / "docker-compose.yml").read_text(encoding="utf-8"), re.MULTILINE)
    record(
        "compose_no_hardcoded_bucket",
        hardcoded_bucket is None,
        "no literal bucket name in the compose file",
    )

    shared = all(
        services[name].get("networks") == ["cloudarchive-net"] for name in ("node1", "node2", "nginx")
    )
    record(
        "compose_shared_network",
        shared,
        "all three services join cloudarchive-net so they resolve each other by name",
    )

    record(
        "compose_healthchecks",
        all("healthcheck" in services[name] for name in ("node1", "node2")),
        "both nodes define a health check",
    )

    record(
        "compose_nginx_profile",
        services["nginx"].get("profiles") == ["bonus"],
        "the proxy is an opt-in profile, so the core deployment stays two nodes",
    )

    record(
        "compose_image_reuse",
        services["node1"].get("image") == services["node2"].get("image"),
        "both nodes run the same image with different environment",
    )


# --- 3. Nginx -------------------------------------------------------------


def check_nginx() -> None:
    raw = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")

    record(
        "nginx_upstream_both_nodes",
        "server node1:5000" in raw and "server node2:5000" in raw,
        "both containers are upstreams",
    )
    record("nginx_algorithm", "least_conn;" in raw, "least_conn balancing")
    record(
        "nginx_failover",
        "max_fails=" in raw and "proxy_next_upstream" in raw,
        "failed upstreams are retried on the other node",
    )
    record(
        "nginx_blocks_internal",
        bool(re.search(r"location /internal/\s*\{[^}]*return 403", raw)),
        "/internal/* is refused at the edge",
    )
    record(
        "nginx_upload_limit_above_app",
        "client_max_body_size 26m" in raw,
        "26m body limit lets Flask produce the JSON 413/400 instead of Nginx's HTML page",
    )
    record(
        "nginx_no_duplicate_node_headers",
        "add_header X-Served-By" not in raw,
        "node identity headers pass through once, not twice",
    )

    # Parse with the real binary when it is available.
    nginx_bin = subprocess.run(["bash", "-lc", "command -v nginx"], capture_output=True, text=True)
    if nginx_bin.returncode != 0:
        record("nginx_syntax", False, "nginx binary not available; cannot parse the config")
        return

    prefix = Path(tempfile.mkdtemp(prefix="ca-nginx-validate-"))
    for sub in ("logs", "body", "proxy", "fastcgi", "uwsgi", "scgi"):
        (prefix / sub).mkdir(parents=True, exist_ok=True)

    import pwd

    user_line = ""
    try:
        user_line = f"user {pwd.getpwuid(os.getuid()).pw_name};\n"
    except KeyError:
        pass

    rendered = (
        raw.replace("server node1:5000", "server 127.0.0.1:19001")
        .replace("server node2:5000", "server 127.0.0.1:19002")
        .replace("listen 80;", "listen 19090;")
        .replace("/var/log/nginx/access.log", str(prefix / "logs" / "access.log"))
        .replace("/var/log/nginx/error.log", str(prefix / "logs" / "error.log"))
        .replace(
            "worker_processes auto;",
            "worker_processes 1;\n"
            f"{user_line}"
            f"pid {prefix}/nginx.pid;\n"
            f"error_log {prefix}/logs/error.log warn;",
        )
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
    if not Path("/etc/nginx/mime.types").exists():
        rendered = rendered.replace("include       /etc/nginx/mime.types;", "")

    config = prefix / "nginx.conf"
    config.write_text(rendered, encoding="utf-8")
    test = subprocess.run(
        ["nginx", "-t", "-p", str(prefix) + "/", "-c", str(config)],
        capture_output=True,
        text=True,
        check=False,
    )
    detail = (test.stderr or test.stdout).strip().splitlines()
    record(
        "nginx_syntax",
        test.returncode == 0,
        detail[-1] if detail else "nginx -t produced no output",
    )


# --- 4. IAM ---------------------------------------------------------------


def check_iam() -> None:
    policy_path = ROOT / "iam" / "ec2-s3-least-privilege.json"
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        record("iam_valid_json", False, str(exc))
        return
    record("iam_valid_json", True, f"{len(policy.get('Statement', []))} statements")

    statements = policy.get("Statement", [])
    actions = []
    for statement in statements:
        if statement.get("Effect") != "Allow":
            continue
        action = statement.get("Action")
        actions.extend(action if isinstance(action, list) else [action])

    record(
        "iam_no_wildcard_action",
        all("*" not in action for action in actions),
        f"allowed actions: {sorted(set(actions))}",
    )
    record(
        "iam_no_admin_policy",
        "AdministratorAccess" not in json.dumps(policy),
        "no AdministratorAccess anywhere in the policy",
    )

    resources = []
    for statement in statements:
        if statement.get("Effect") != "Allow":
            continue
        resource = statement.get("Resource")
        resources.extend(resource if isinstance(resource, list) else [resource])

    bucket_level = [item for item in resources if item.count("/") == 0]
    object_level = [item for item in resources if item.count("/") > 0]
    record(
        "iam_bucket_vs_object_arns",
        bool(bucket_level) and bool(object_level),
        f"{len(bucket_level)} bucket ARNs, {len(object_level)} object ARNs",
    )
    record(
        "iam_objects_scoped_to_prefixes",
        all("documents/*" in item or "meta/*" in item for item in object_level),
        "write access is limited to the documents/ and meta/ prefixes",
    )
    record(
        "iam_uses_placeholder",
        "BUCKET_NAME_PLACEHOLDER" in json.dumps(policy),
        "the policy ships a placeholder, so nobody deploys the author's bucket by accident",
    )
    record(
        "iam_denies_insecure_transport",
        "aws:SecureTransport" in json.dumps(policy),
        "plain HTTP access to S3 is denied",
    )


# --- 5. runtime configuration guard --------------------------------------


def check_config_guard() -> None:
    """The app must refuse a production boot with a weak/placeholder token.

    The probe imports ``app.settings`` — not ``app.config`` and not ``app`` —
    because that module has no Flask dependency. An earlier version imported
    ``app.config``, which executed the ``app`` package's ``__init__`` and dragged
    in Flask, boto3 and requests; in an environment without those installed the
    check reported a false failure instead of testing the rule. Importing the
    policy module directly makes the check hermetic.
    """
    code = (
        "import json, sys;"
        "sys.path.insert(0, '.');"
        "from app.settings import validate;"
        "import os;"
        "problems = validate(os.environ);"
        "print(json.dumps(problems))"
    )

    def run_probe(overrides: dict[str, str]) -> list[str]:
        env = {key: value for key, value in os.environ.items() if not key.startswith(("S3_", "PEER", "NODE_", "INTERNAL_", "ADMIN_", "ENVIRONMENT", "AWS_"))}
        env.update(overrides)
        out = subprocess.run(
            [sys.executable, "-c", code], cwd=str(ROOT), env=env, capture_output=True, text=True
        )
        try:
            return json.loads(out.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            return [f"probe failed: {out.stderr.strip()[-200:] or 'no output'}"]

    placeholder = run_probe(
        {
            "ENVIRONMENT": "production",
            "S3_BUCKET": "cloudarchive-production-guard",
            "INTERNAL_TOKEN": "change-me",
            "PEERS": "",
            "PEER_PRIORITIES": "",
        }
    )
    record(
        "production_rejects_placeholder_token",
        any("INTERNAL_TOKEN" in problem for problem in placeholder),
        f"{len(placeholder)} problem(s): {placeholder[0] if placeholder else 'none'}",
    )

    override = run_probe(
        {
            "ENVIRONMENT": "production",
            "S3_BUCKET": "cloudarchive-production-guard",
            "INTERNAL_TOKEN": "a" * 48,
            "S3_ENDPOINT_URL": "http://127.0.0.1:5010",
            "PEERS": "",
            "PEER_PRIORITIES": "",
        }
    )
    record(
        "production_rejects_local_s3_override",
        any("S3_ENDPOINT_URL" in problem for problem in override),
        f"{len(override)} problem(s): {override[0] if override else 'none'}",
    )

    clean = run_probe(
        {
            "ENVIRONMENT": "production",
            "S3_BUCKET": "cloudarchive-production-guard",
            "INTERNAL_TOKEN": "b" * 48,
            "PEERS": "",
            "PEER_PRIORITIES": "",
            "S3_ENDPOINT_URL": "",
        }
    )
    record(
        "production_accepts_a_valid_environment",
        clean == [],
        "a correctly configured production environment reports no problems"
        if not clean
        else f"unexpected problems: {clean}",
    )

    # The policy module must stay importable without the web stack. This is the
    # structural guarantee behind the two checks above.
    source = (ROOT / "app" / "settings.py").read_text(encoding="utf-8")
    record(
        "settings_module_is_flask_free",
        not re.search(r"^\s*(from|import)\s+flask", source, re.MULTILINE),
        "app/settings.py imports no Flask symbol, so config rules are testable alone",
    )


# --- 6. administrative surface ------------------------------------------


def check_admin_protection() -> None:
    """Operator routes must be guarded in code and refused at the proxy."""
    source = (ROOT / "app" / "routes" / "monitoring.py").read_text(encoding="utf-8")

    guarded = {}
    for route in ("/api/admin/seed", "/api/admin/check/<doc_id>", "/api/election/start"):
        block = source.split(f'"{route}"', 1)
        following = block[1].split("def ", 1)[0] if len(block) > 1 else ""
        guarded[route] = "@admin_only" in following

    record(
        "admin_routes_require_an_operator_token",
        all(guarded.values()),
        "seed, storage check and manual election all use admin_only"
        if all(guarded.values())
        else f"unguarded: {[route for route, ok in guarded.items() if not ok]}",
    )

    security = (ROOT / "app" / "utils" / "security.py").read_text(encoding="utf-8")
    record(
        "admin_token_compared_in_constant_time",
        "hmac.compare_digest" in security,
        "the operator token is compared with hmac.compare_digest",
    )

    nginx = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    record(
        "nginx_blocks_admin_prefix",
        bool(re.search(r"location\s+/api/admin/\s*\{[^}]*return 403", nginx)),
        "the proxy refuses the whole /api/admin/ prefix, not just /seed",
    )

    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    # Match the YAML key, not the shell expansion: "${ADMIN_TOKEN:-}" also
    # contains the substring "ADMIN_TOKEN:" and would inflate a naive count.
    token_lines = re.findall(r"^\s+ADMIN_TOKEN:\s*(.+)$", compose, re.MULTILINE)
    record(
        "compose_passes_operator_token",
        len(token_lines) == 2 and all("${ADMIN_TOKEN" in line for line in token_lines),
        f"{len(token_lines)} node(s) receive ADMIN_TOKEN from the environment, "
        "never from a literal value",
    )


def main() -> int:
    print("CloudArchive deployment artefact validation\n")
    check_dockerfile()
    check_dockerignore()
    check_compose()
    check_nginx()
    check_iam()
    check_config_guard()
    check_admin_protection()

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n{passed}/{total} checks passed")
    if passed == total:
        print(
            "Validation PASSED: the Dockerfile, compose file, proxy config and IAM policy are "
            "internally consistent. Image build and container startup still require a Docker "
            "daemon and are reported as NOT TESTED."
        )
        return 0
    print("Validation FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())