#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Start two CloudArchive nodes locally, WITHOUT Docker.
#
#   ./scripts/start.sh              # node 1 on :8000, node 2 on :8001
#   ./scripts/start.sh --single     # one node on :8000 (no election)
#
# This is the fastest way to see leader election on a laptop. The two processes
# are independent operating-system processes with separate memories; they share
# only S3, exactly like the containers.
#
# Requirements: Python 3.10+, dependencies from requirements.txt, and AWS
# credentials (instance role on EC2, or a profile locally) for uploads to work.
# ---------------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"
SINGLE=0
[[ "${1:-}" == "--single" ]] && SINGLE=1

if ! "$PYTHON" -c "import flask, boto3, requests" 2>/dev/null; then
  echo "error: dependencies missing. Install them with:" >&2
  echo "  $PYTHON -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt" >&2
  exit 1
fi

# Validate configuration without importing Flask: app/config.py only needs os/re.
"$PYTHON" - <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("cloudarchive_config", "app/config.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

problems = module.Config.validate()
for problem in problems:
    print(f"config: {problem}")
if problems and module.Config.is_production():
    sys.exit("refusing to start in production with the problems listed above")
if not problems:
    print("config: OK")
PY

if [[ -z "${S3_BUCKET:-}" ]]; then
  echo "note: S3_BUCKET is empty — the UI will load, but uploads will return 503."
fi

TOKEN="${INTERNAL_TOKEN:-$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')}"

start_node() {
  local id="$1" priority="$2" port="$3" peer_port="$4" peer_priority="$5" label="$6"
  echo "starting $label: node $id (priority $priority) on http://127.0.0.1:$port"
  env \
    ENVIRONMENT="${ENVIRONMENT:-development}" \
    NODE_ID="$id" \
    NODE_PRIORITY="$priority" \
    NODE_PORT="$port" \
    PEERS="http://127.0.0.1:$peer_port" \
    PEER_PRIORITIES="http://127.0.0.1:$peer_port=$peer_priority" \
    INTERNAL_TOKEN="$TOKEN" \
    HEARTBEAT_INTERVAL_SECONDS="${HEARTBEAT_INTERVAL_SECONDS:-2}" \
    FAILURE_TIMEOUT_SECONDS="${FAILURE_TIMEOUT_SECONDS:-6}" \
    "$PYTHON" run.py > "/tmp/cloudarchive-node${id}.log" 2>&1 &
  echo "  pid $!  log /tmp/cloudarchive-node${id}.log"
}

if [[ "$SINGLE" == "1" ]]; then
  start_node 1 10 8000 0 0 "single node"
else
  start_node 1 10 8000 8001 20 "node 1"
  sleep 1
  start_node 2 20 8001 8000 10 "node 2"
fi

cat <<'EOF'

Open http://127.0.0.1:8000 (node 1) and http://127.0.0.1:8001 (node 2).
The monitoring page shows both nodes and the live coordination log.

Stop everything with:  pkill -f "python3 run.py"
EOF

wait