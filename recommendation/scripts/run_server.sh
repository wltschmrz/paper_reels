#!/usr/bin/env bash
# Start the web server with the daily scheduler. Settings come from recommendation/.env.
set -euo pipefail
REC="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REC"
set -a; [ -f .env ] && . ./.env; set +a
# public URL written by scripts/run_tunnel.sh (re-read for every e-mail)
export SR_BASE_URL_FILE="${SR_BASE_URL_FILE:-$REC/data/base_url.txt}"
export SR_SCHEDULER="${SR_SCHEDULER:-1}"
exec "${PYTHON:-python}" -m scholar_rec serve --port "${PORT:-8618}"
