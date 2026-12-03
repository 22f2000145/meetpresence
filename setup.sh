#!/usr/bin/env bash
# One-time setup: Python environment, OCR model and the Cloudflare tunnel client.
# Safe to run again; it only fetches what is missing.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "Python 3.11+ is required (install python3 and python3-venv)." >&2
  exit 1
fi
if ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  echo "Python 3.11+ is required; found $("$PY" --version 2>&1)." >&2
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "==> Creating .venv"
  "$PY" -m venv .venv
fi
echo "==> Installing Python packages"
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements.txt
.venv/bin/python -m pip install -q --upgrade yt-dlp   # YouTube changes often

echo "==> OCR model"
./download-tessdata.sh

if [ "${SKIP_TUNNEL:-0}" != "1" ]; then
  if [ -x bin/cloudflared ]; then
    echo "==> Cloudflare tunnel client already present"
  else
    echo "==> Cloudflare tunnel client"
    ./download-cloudflared.sh
  fi
fi

echo "==> Checking the install"
.venv/bin/python -c "import tesserocr, PIL, yt_dlp, imageio_ffmpeg; print('packages OK')"
if ! command -v node >/dev/null 2>&1; then
  echo "note: Node.js is not installed. YouTube downloads work more reliably with it (sudo apt install nodejs)."
fi
.venv/bin/python -m unittest -q 2>&1 | tail -1

echo
echo "Setup complete. Next:"
echo "  ./start-web.sh            # web app + public link (password protected)"
echo "  ./start-web.sh --local    # web app on this computer only"
echo "  ./meetpresence LINK       # command line"
