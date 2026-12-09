#!/usr/bin/env bash
# ChessBuddy setup: venv + deps + engine (with graceful fallbacks).
set -e
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv
  else
    python3 -m venv .venv
  fi
fi
if command -v uv >/dev/null 2>&1; then
  uv pip install -q -r requirements.txt
else
  .venv/bin/pip install -q -r requirements.txt
fi
echo "python deps: OK"

# --- chess engine (Stockfish). Any of these is fine; order: bundled > PATH > download > mock
SF="engine/stockfish/stockfish-linux-x86-64-universal"
if [ -x "$SF" ]; then
  echo "engine: bundled Stockfish found"
elif command -v stockfish >/dev/null 2>&1; then
  echo "engine: system stockfish found on PATH"
else
  echo "engine: no Stockfish found — trying to download the official binary…"
  mkdir -p engine
  if curl -sL --fail --max-time 180 -o /tmp/sf.tar.gz \
      "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-linux-x86-64-universal.tar.gz"; then
    tar -xzf /tmp/sf.tar.gz -C engine/
    chmod +x "$SF"
    echo "engine: Stockfish 19 downloaded into engine/"
  else
    echo "engine: download failed."
    echo "  The app still runs with the built-in MockFish fallback engine."
    echo "  For the real engine:  sudo apt install stockfish   (or rerun this script)"
  fi
fi
echo
echo "Done. Start the app:   ./run.sh"
echo "Then open:             http://127.0.0.1:8123/"
