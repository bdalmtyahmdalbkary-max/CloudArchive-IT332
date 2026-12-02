#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Full test entry point.
#
#   ./scripts/test_cluster.sh            # unit tests + real two-process cluster
#   ./scripts/test_cluster.sh --fast     # unit tests only
#
# Exit code is non-zero if any stage fails. Output is written to be quotable in
# the report: each stage prints exactly what it proved.
# ---------------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"
FAST=0
[[ "${1:-}" == "--fast" ]] && FAST=1

echo "== 1. Unit and integration tests (no AWS calls) =="
"$PYTHON" -m pytest -q
echo

echo "== 2. Static checks =="
# Compose file must stay parseable and must not hard-code a bucket name.
"$PYTHON" - <<'PY'
import sys
try:
    import yaml
except ImportError:
    print("skip: PyYAML not installed, compose syntax check skipped")
else:
    with open("docker-compose.yml", encoding="utf-8") as handle:
        compose = yaml.safe_load(handle)
    services = compose.get("services", {})
    assert {"node1", "node2"} <= set(services), "both nodes must be defined"
    for name in ("node1", "node2"):
        env = services[name]["environment"]
        assert "S3_BUCKET" in env, f"{name} must receive S3_BUCKET from the environment"
    assert "nginx" in services, "the load balancer must be defined"
    print("compose: two nodes + nginx defined; bucket supplied by environment")
PY

# The load balancer must block inter-node traffic before proxying.
if grep -q "location /internal/" nginx/nginx.conf && \
   awk '/location \/internal\//,/^        }/' nginx/nginx.conf | grep -q "return 403"; then
  echo "nginx: /internal/ is blocked with 403"
else
  echo "nginx: FAILED - /internal/ is not blocked" >&2
  exit 1
fi

# No AWS access keys may be committed.
if grep -rEo "AKIA[0-9A-Z]{16}" app scripts iam run.py 2>/dev/null | head -n 1 | grep -q .; then
  echo "secrets: FAILED - an AWS access key id was found in the source tree" >&2
  exit 1
fi
echo "secrets: no AWS access key ids in app/, scripts/, iam/"

# Optional: validate the nginx configuration when the binary is available.
if command -v nginx >/dev/null 2>&1; then
  TMP_CONF="$(mktemp -d)"
  mkdir -p "$TMP_CONF/logs"
  sed "s#/var/log/nginx#$TMP_CONF/logs#g" nginx/nginx.conf > "$TMP_CONF/nginx.conf"
  if nginx -t -p "$TMP_CONF" -c "$TMP_CONF/nginx.conf" >/dev/null 2>&1; then
    echo "nginx: configuration syntax is valid"
  else
    echo "nginx: configuration syntax check FAILED" >&2
    nginx -t -p "$TMP_CONF" -c "$TMP_CONF/nginx.conf" || true
    rm -rf "$TMP_CONF"
    exit 1
  fi
  rm -rf "$TMP_CONF"
else
  echo "nginx: binary not installed, runtime configuration test SKIPPED (not verified)"
fi
echo

if [[ "$FAST" == "1" ]]; then
  echo "Fast mode: skipping the two-process cluster test."
  exit 0
fi

echo "== 3. Real two-process cluster: election, crash, recovery =="
"$PYTHON" scripts/verify_cluster.py
echo
echo "All executed checks passed."
echo "Not covered here (requires AWS/Docker): live S3 upload, IAM role,"
echo "container networking and Nginx runtime balancing."