"""Configuration: environment variables + auto-detection (DESIGN.md §12).

Engine resolution order:
  1. CHESSBUDDY_ENGINE env var (path to a UCI binary; "mock" forces MockFish)
  2. `stockfish` on PATH (e.g. `sudo apt install stockfish`)
  3. a bundled binary under engine/stockfish/ (downloaded by setup.sh)
  4. none -> MockFish, the in-repo UCI mock (backend/mock_engine.py)
"""
from __future__ import annotations

import glob
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOCK_ENGINE = Path(__file__).resolve().parent / "mock_engine.py"
WEB_DIR = ROOT / "web"


def detect_engine() -> str | None:
    env = os.environ.get("CHESSBUDDY_ENGINE", "").strip()
    if env.lower() == "mock":
        return None
    if env:
        if Path(env).exists():
            return env
        # A bare name like "stockfish" is also allowed.
        found = shutil.which(env)
        if found:
            return found
    found = shutil.which("stockfish")
    if found:
        return found
    for cand in sorted(glob.glob(str(ROOT / "engine" / "stockfish" / "stockfish-*"))):
        if os.access(cand, os.X_OK):
            return cand
    return None


DATA_DIR = Path(os.environ.get("CHESSBUDDY_DATA", str(ROOT / "data")))
DB_PATH = Path(os.environ.get("CHESSBUDDY_DB", str(DATA_DIR / "chessbuddy.db")))
ENGINE_PATH = detect_engine()
ENGINE_POOL_SIZE = int(os.environ.get("CHESSBUDDY_ENGINE_POOL", "3"))
HINT_TIME_S = float(os.environ.get("CHESSBUDDY_HINT_TIME", "0.7"))
HINT_DEPTH = int(os.environ.get("CHESSBUDDY_HINT_DEPTH", "15"))
ANALYSIS_TIME_S = float(os.environ.get("CHESSBUDDY_ANALYSIS_TIME", "0.25"))
ANALYSIS_DEPTH = int(os.environ.get("CHESSBUDDY_ANALYSIS_DEPTH", "15"))
HOST = os.environ.get("CHESSBUDDY_HOST", "127.0.0.1")
PORT = int(os.environ.get("CHESSBUDDY_PORT", "8123"))  # 8000 is taken on this host


def engine_command() -> tuple[list[str], bool]:
    """Return (command argv, is_mock)."""
    if ENGINE_PATH:
        return [ENGINE_PATH], False
    return [sys.executable, str(MOCK_ENGINE)], True
