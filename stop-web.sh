#!/usr/bin/env bash
# Stop the MeetPresence server and tunnel started by start-web.sh.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
for name in web cloudflared; do
  file="logs/$name.pid"
  if [ -f "$file" ]; then
    kill "$(cat "$file")" 2>/dev/null || true
    rm -f "$file"
  fi
done
# Also stop copies started by hand or by an older version of start-web.sh.
pkill -f "webapp.py --host 127.0.0.1" 2>/dev/null || true
pkill -f "cloudflared tunnel --url http://127.0.0.1" 2>/dev/null || true
echo "MeetPresence stopped."
