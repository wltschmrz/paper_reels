#!/usr/bin/env bash
# Continuous backfill of older AI papers (arXiv -> embed -> label -> map -> citations). Runs until stopped.
set -euo pipefail
REC="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REC"
set -a; [ -f .env ] && . ./.env; set +a
exec "${PYTHON:-python}" -m scholar_rec grow "$@"
