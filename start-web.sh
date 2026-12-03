#!/usr/bin/env bash
# Start MeetPresence and, unless --local is given, a Cloudflare quick tunnel.
#
#   ./start-web.sh            local URL + public https URL (password protected)
#   ./start-web.sh --local    local URL only, no password
#
# Environment: PORT (default 8765), MEETPRESENCE_PASSWORD (default: generated
# once and kept in .web-password).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

TUNNEL=1
case "${1:-}" in
  --local) TUNNEL=0 ;;
  "") ;;
  *) echo "usage: $0 [--local]" >&2; exit 2 ;;
esac
PORT="${PORT:-8765}"
LOCAL="http://127.0.0.1:$PORT"

if [ ! -x .venv/bin/python ] || [ ! -s tessdata/eng.traineddata ]; then
  echo "Not set up yet. Run ./setup.sh first." >&2
  exit 1
fi
if [ "$TUNNEL" = 1 ] && [ ! -x bin/cloudflared ]; then
  echo "Tunnel client missing; fetching it ..."
  ./download-cloudflared.sh
fi
mkdir -p logs output/auto/records

# A public link always gets a password. Reuse the saved one so it stays stable.
PASSWORD="${MEETPRESENCE_PASSWORD:-}"
if [ "$TUNNEL" = 1 ] && [ -z "$PASSWORD" ]; then
  if [ ! -s .web-password ]; then
    (umask 077; .venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(9))' > .web-password)
  fi
  PASSWORD="$(cat .web-password)"
fi

# Restart the server so the password setting always matches this run.
if [ -f logs/web.pid ] && kill -0 "$(cat logs/web.pid)" 2>/dev/null; then
  kill "$(cat logs/web.pid)" 2>/dev/null || true
  sleep 1
fi
if curl -sf -m 3 "$LOCAL/healthz" >/dev/null 2>&1; then
  echo "Port $PORT is used by another program. Stop it, or run: PORT=9000 $0 $*" >&2
  exit 1
fi
MEETPRESENCE_PASSWORD="$PASSWORD" setsid nohup .venv/bin/python -u webapp.py --host 127.0.0.1 --port "$PORT" \
  > logs/web.log 2>&1 < /dev/null &
echo $! > logs/web.pid
for _ in $(seq 1 40); do
  curl -sf -m 3 "$LOCAL/healthz" >/dev/null 2>&1 && break
  sleep 0.5
done
if ! curl -sf -m 3 "$LOCAL/healthz" >/dev/null 2>&1; then
  echo "The web app did not start. Last lines of logs/web.log:" >&2
  tail -n 20 logs/web.log >&2
  exit 1
fi

echo "Local:    $LOCAL"
[ "$TUNNEL" = 1 ] || { echo "(no public link; run without --local for one)"; exit 0; }

tunnel_url() { grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' logs/cloudflared.log 2>/dev/null | tail -1 || true; }
if ! { [ -f logs/cloudflared.pid ] && kill -0 "$(cat logs/cloudflared.pid)" 2>/dev/null; }; then
  : > logs/cloudflared.log
  setsid nohup ./bin/cloudflared tunnel --url "$LOCAL" --no-autoupdate \
    --logfile logs/cloudflared.log > /dev/null 2>&1 < /dev/null &
  echo $! > logs/cloudflared.pid
fi
URL=""
for _ in $(seq 1 45); do
  URL="$(tunnel_url)"
  [ -n "$URL" ] && break
  sleep 1
done
if [ -z "$URL" ]; then
  echo "Public link not ready. The app still works locally. See logs/cloudflared.log." >&2
  exit 1
fi
echo "Public:   $URL"
echo "Password: $PASSWORD   (any user name)"
echo
echo "The public link changes when the tunnel restarts. Stop everything with ./stop-web.sh"
