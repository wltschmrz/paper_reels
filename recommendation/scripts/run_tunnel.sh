#!/usr/bin/env bash
# Public HTTPS address for testing (Cloudflare quick tunnel -> localhost:$PORT), restarted when it dies.
# The random URL is written to data/base_url.txt, which the server uses for links in e-mails.
# Needs `cloudflared` on the PATH. For production use your own domain and set SR_BASE_URL instead.
set -uo pipefail
REC="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$REC/data"; LOG="$REC/data/tunnel.log"; OUT="$REC/data/base_url.txt"
while true; do
  : > "$LOG"; U=""
  cloudflared tunnel --no-autoupdate --protocol http2 --url "http://localhost:${PORT:-8618}" >> "$LOG" 2>&1 &
  PID=$!
  for _ in $(seq 60); do
    sleep 2; U=$(grep -o "https://[a-z0-9-]*\.trycloudflare\.com" "$LOG" | head -1)
    [ -n "$U" ] && { echo "$U" > "$OUT"; echo "$(date '+%F %T') tunnel up: $U"; break; }
    kill -0 $PID 2>/dev/null || break
  done
  if [ -z "$U" ]; then echo "$(date '+%F %T') no tunnel URL (rate limited?), retry in 10 min"; kill $PID 2>/dev/null; sleep 600; continue; fi
  fails=0
  while kill -0 $PID 2>/dev/null; do
    sleep 60
    if curl -s -o /dev/null --max-time 20 -w "%{http_code}" "$U/" | grep -q 200; then fails=0; else fails=$((fails+1)); fi
    [ $fails -ge 3 ] && { echo "$(date '+%F %T') tunnel unhealthy, restarting"; kill $PID; break; }
  done
  sleep 5
done
