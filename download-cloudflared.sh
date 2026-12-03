#!/usr/bin/env bash
# Fetch the Cloudflare Tunnel client used by start-web.sh.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
mkdir -p bin
case "$(uname -m)" in
  x86_64|amd64) arch=amd64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac
curl -fsSL --retry 2 -o bin/cloudflared \
  "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$arch"
chmod +x bin/cloudflared
echo "saved bin/cloudflared"
