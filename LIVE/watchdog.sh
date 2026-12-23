#!/bin/bash
# Thin wrapper to run LIVE/watchdog.py alongside run_bot_loop.sh (macOS / Linux).
# Never spawns live_bot_v20.py, never closes positions, never touches orders.
set -u
DIR="${WATCHDOG_DIR:-$(cd "$(dirname "$0")" && pwd)}"
PYTHON_BIN="${WATCHDOG_PYTHON:-$DIR/venv/bin/python}"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3 || echo /usr/bin/python3)"
fi
exec "$PYTHON_BIN" "$DIR/watchdog.py" --dir "$DIR" "$@"
