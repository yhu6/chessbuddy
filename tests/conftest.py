"""Shared test fixtures. MockFish is spawned through the real UCI interface
(popen_uci subprocess), so tests exercise the exact production code path —
only the binary differs."""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.analysis import AnalysisRunner  # noqa: E402
from backend.engine import EngineManager  # noqa: E402
from backend.game import GameService  # noqa: E402
from backend.store import Store  # noqa: E402
from backend.ws import Hub  # noqa: E402

MOCK_CMD = [sys.executable, str(ROOT / "backend" / "mock_engine.py")]


def make_service(db_path):
    """A fresh service stack backed by MockFish (same UCI interface)."""
    store = Store(db_path)
    engines = EngineManager(MOCK_CMD)
    service = GameService(store, engines, Hub())
    runner = AnalysisRunner(store, engines)
    return service, store, engines, runner


def run_scenario(fn):
    """Run an async scenario in its own loop (engines spawn inside it)."""
    return asyncio.run(fn)
