#!/usr/bin/env bash
# Stop the MeetPresence server and tunnel.
set -euo pipefail
pkill -f "webapp.py --host 127.0.0.1" 2>/dev/null || true
pkill -f "cloudflared tunnel --url http://127.0.0.1" 2>/dev/null || true
echo "MeetPresence stopped."
