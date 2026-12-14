#!/usr/bin/env bash
# Start the integrated service on this machine as one website (docs/INTEGRATED_SERVICE.md):
#   owner API 127.0.0.1:8000 + video worker (Claude + Docker sandbox) + SSH tunnel to the QA GPU server
#   + the public recommendation web server :8618.
# The QA model itself runs on the GPU server (backend/qa/server.py, 127.0.0.1:8100 there).
#
#   QA_SSH="-p 52640 user@59.29.246.27" scripts/serve_all.sh     # with the QA tunnel
#   scripts/serve_all.sh                                          # without QA (questions are stored)
#
# Ctrl+C stops everything this script started. Logs: logs/*.log
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOGS="$ROOT/logs"; mkdir -p "$LOGS"
PIDS=()
stop() { for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done; wait 2>/dev/null; }
trap stop EXIT INT TERM

start() {  # name, command...
  local name=$1; shift
  "$@" > "$LOGS/$name.log" 2>&1 &
  PIDS+=($!); echo "started $name (pid $!, log logs/$name.log)"
}

cd "$ROOT/backend"
start owner-api ../.venv/bin/python -m uvicorn app.api:app --host 127.0.0.1 --port 8000
start worker ../.venv/bin/python -m app.worker

if [ -n "${QA_SSH:-}" ]; then
  # local 127.0.0.1:8100 -> GPU server 127.0.0.1:8100 (the QA port is never exposed publicly)
  # shellcheck disable=SC2086
  start qa-tunnel ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -L 8100:127.0.0.1:8100 $QA_SSH
fi

sleep 3
curl -sf http://127.0.0.1:8000/api/health > /dev/null && echo "owner API ok" || echo "owner API not up yet: see logs/owner-api.log"
if [ -n "${QA_SSH:-}" ]; then
  curl -sf --max-time 5 http://127.0.0.1:8100/health && echo || echo "QA server not reachable through the tunnel: see logs/qa-tunnel.log"
fi

cd "$ROOT/recommendation"
REC_PY="$ROOT/recommendation/.venv/bin/python"
[ -x "$REC_PY" ] || REC_PY=python
echo "web: http://0.0.0.0:${PORT:-8618}  (Ctrl+C to stop all)"
PYTHON="$REC_PY" scripts/run_server.sh
