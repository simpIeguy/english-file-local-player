#!/usr/bin/env bash
# =============================================================================
#  English File Local Player - one-click setup + launch (macOS / Linux)
# =============================================================================
#  Creates a local virtual environment (.venv), installs the dependencies and
#  starts the offline player at http://127.0.0.1:8765.  Requires Python 3.11+.
#
#  Your English File library (SOURCE_ROOT) is only read, never modified.
#  Press Ctrl+C to stop the server.
# =============================================================================

set -euo pipefail
cd "$(dirname "$0")"

PORT=8765
URL="http://127.0.0.1:${PORT}"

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

# --- 3. Install the dependencies ---------------------------------------------
echo "Installing dependencies ..."
pip install -r requirements.txt

# --- 4. Start the server in the background -----------------------------------
echo
echo "Starting English File Local Player at ${URL}"
echo "A browser window will open in 2 seconds. Press Ctrl+C to stop the server."
echo

# Stop the background uvicorn when this script exits (Ctrl+C included).
trap 'kill $(jobs -p)' EXIT

python3 -m uvicorn src.server:app --host 127.0.0.1 --port "${PORT}" --log-level warning &

# --- 5. Wait, then open the browser (open on macOS, xdg-open on Linux) -------
sleep 2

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
