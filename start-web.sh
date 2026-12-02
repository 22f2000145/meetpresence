#!/usr/bin/env bash
# Start MeetPresence. Prints the local URL and, when available, a public tunnel URL.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
mkdir -p logs output/auto/records
PORT="${PORT:-8765}"

if ! curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  setsid nohup .venv/bin/python -u webapp.py --host 127.0.0.1 --port "$PORT" \
    > logs/web.log 2>&1 < /dev/null &
  for _ in $(seq 1 20); do
    curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
    sleep 0.5
  done
fi

echo "Local: http://127.0.0.1:$PORT"

if [ ! -x bin/cloudflared ]; then
  echo "Public tunnel skipped: run ./download-cloudflared.sh first."
  exit 0
fi

if ! pgrep -f "cloudflared tunnel --url http://127.0.0.1:$PORT" >/dev/null 2>&1; then
  : > logs/cloudflared.log
  setsid nohup ./bin/cloudflared tunnel --url "http://127.0.0.1:$PORT" \
    --no-autoupdate --logfile logs/cloudflared.log >/dev/null 2>&1 < /dev/null &
  for _ in $(seq 1 30); do
    if grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' logs/cloudflared.log | head -1 | grep .; then
      exit 0
    fi
    sleep 1
  done
fi
grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' logs/cloudflared.log | head -1
