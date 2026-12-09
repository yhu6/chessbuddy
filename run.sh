#!/usr/bin/env bash
# ChessBuddy launcher.
#   ./run.sh          — serve on 127.0.0.1:8123 (local play only)
#   ./run.sh --lan    — serve on 0.0.0.0 (share game links on your network)
# Env overrides: CHESSBUDDY_HOST, CHESSBUDDY_PORT, CHESSBUDDY_ENGINE, CHESSBUDDY_DB
cd "$(dirname "$0")"
HOST="${CHESSBUDDY_HOST:-127.0.0.1}"
PORT="${CHESSBUDDY_PORT:-8123}"
BIND="$HOST"
if [ "$1" = "--lan" ]; then
  BIND="0.0.0.0"
  echo "NOTE: binding to all interfaces. Game URLs contain secret tokens —"
  echo "      only share them with people you want in the game."
fi
if [ ! -x .venv/bin/uvicorn ]; then
  echo "venv missing — run ./setup.sh first"; exit 1
fi
echo "ChessBuddy → http://$BIND:$PORT/"
exec .venv/bin/uvicorn backend.main:app --host "$BIND" --port "$PORT"
