#!/usr/bin/env bash
# =============================================================================
#  English File Local Player - one-click setup + launch (macOS / Linux)
# =============================================================================
#  Creates a local virtual environment (.venv), installs the dependencies and
#  starts the offline player at http://127.0.0.1:8765.  Requires Python 3.11+.
#
#  LAN classroom mode:  bash setup_and_run.sh --lan
#  (binds 0.0.0.0 and prints the http://192.168.x.x:8765 addresses to share).
#
#  Your English File library (SOURCE_ROOT) is only read, never modified.
#  Press Ctrl+C to stop the server.
# =============================================================================

set -euo pipefail
cd "$(dirname "$0")"

PORT=8765
URL="http://127.0.0.1:${PORT}"

# --- 0. Optional LAN mode (Gate 14A) -----------------------------------------
#   bash setup_and_run.sh --lan   -> bind 0.0.0.0 and print the classroom URLs
LAN=0
for arg in "$@"; do
  case "$arg" in
    --lan) LAN=1 ;;
    -h|--help)
      echo "Usage: bash setup_and_run.sh [--lan]"
      echo "  --lan   listen on 0.0.0.0 so students on the local network can connect"
      exit 0
      ;;
  esac
done

HOST="127.0.0.1"
if [ "${LAN}" -eq 1 ]; then
  HOST="0.0.0.0"
  export EF_HOST="0.0.0.0"
fi

# --- 1. Make sure a real Python 3 interpreter is available --------------------
if ! command -v python3 >/dev/null 2>&1; then
  echo
  echo "Python 3 was not found in PATH."
  echo
  echo "[RU] Python 3 не найден в PATH."
  echo "[RU] Скачайте Python 3.11+ с https://www.python.org/downloads/"
  echo "[EN] Install Python 3.11+ from https://www.python.org/downloads/"
  echo
  exit 1
fi

# --- 2. Create and activate the virtual environment --------------------------
if [ ! -d ".venv" ]; then
  echo "Creating virtual environment .venv ..."
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
. ".venv/bin/activate"

# --- 3. Install the dependencies (skip when already present so offline runs work) ---
if ! python3 -c "import fastapi, uvicorn, pymupdf, starlette; assert tuple(map(int, starlette.__version__.split('.')[:2])) >= (1, 10)" >/dev/null 2>&1; then
  echo "Installing dependencies ..."
  pip install -r requirements.txt
fi

# --- 4. Start the server in the background -----------------------------------
echo
if [ "${LAN}" -eq 1 ]; then
  echo "LAN mode: students on this network can open one of these addresses:"
  python3 - <<'PY'
import socket
addrs = set()
try:
    for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
        addrs.add(info[4][0])
except OSError:
    pass
for ip in sorted(addrs):
    if not ip.startswith("127."):
        print("  http://%s:8765" % ip)
PY
  echo "Local (this computer): ${URL}"
  echo "Remote Library Setup: use the Admin PIN printed below by the server."
else
  echo "Starting English File Local Player at ${URL}"
fi
echo "A browser window will open once the server is ready. Press Ctrl+C to stop."
echo

# Stop the background uvicorn when this script exits (Ctrl+C included).
trap 'PIDS=$(jobs -p || true); if [ -n "${PIDS}" ]; then kill ${PIDS} 2>/dev/null || true; fi' EXIT

python3 -m uvicorn src.server:app --host "${HOST}" --port "${PORT}" --log-level warning &

# --- 5. Wait for readiness, then open the browser (open on macOS, xdg-open on Linux) ---
python3 - <<'PY'
import time, urllib.request
end = time.time() + 15
while time.time() < end:
    try:
        if urllib.request.urlopen("http://127.0.0.1:8765/api/setup/status", timeout=1).status == 200:
            break
    except Exception:
        time.sleep(0.3)
PY

case "$(uname -s)" in
  Darwin)
    command -v open >/dev/null 2>&1 && open "${URL}" || true
    ;;
  Linux)
    command -v xdg-open >/dev/null 2>&1 && xdg-open "${URL}" || true
    ;;
  *)
    echo "Open ${URL} in your browser."
    ;;
esac

# --- 6. Keep running until the user stops us ---------------------------------
wait
