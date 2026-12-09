"""Engine-level tests.

MockFish tests always run (same UCI interface as production). The
Stockfish test runs only when a real engine binary is available —
auto-skipped otherwise (CI stays deterministic).
"""
import asyncio
import glob
import sys
from pathlib import Path

import chess
import pytest

from backend.engine import EngineManager

from conftest import MOCK_CMD

ROOT = Path(__file__).resolve().parent.parent
SF_GLOB = str(ROOT / "engine" / "stockfish" / "stockfish-*")
SF_BINARIES = [p for p in sorted(glob.glob(SF_GLOB)) if p.endswith("universal")] or \
              [p for p in sorted(glob.glob(SF_GLOB))]


def test_mockfish_plays_legal_deterministic(tmp_path):
    async def scenario():
        mgr = EngineManager(MOCK_CMD)
        await mgr.start()
        try:
            assert mgr.is_mock
            board = chess.Board()
            res1 = await mgr.play_move(board, 2)
            assert res1["move"] in board.legal_moves
            res2 = await mgr.play_move(chess.Board(), 2)
            assert res1["move"] == res2["move"]  # deterministic per position+level
            # low level plays a different (random) policy than high level
            # (not guaranteed different, but deterministic in aggregate)
            res_low = await mgr.play_move(chess.Board(), 1)
            assert res_low["move"] in board.legal_moves
        finally:
            await mgr.stop()

    asyncio.run(scenario())


def test_mockfish_analyse(tmp_path):
    async def scenario():
        mgr = EngineManager(MOCK_CMD)
        await mgr.start()
        try:
            board = chess.Board()
            board.push_uci("e2e4")
            info = await mgr.analyse(board, time_s=0.1, depth=10)
            assert info["cp"] is not None
            assert info["pv_uci"] and info["best"]
            assert info["pv_san"]
            # cp is white POV: material was balanced + small check term
            assert -50 <= info["cp"] <= 50
        finally:
            await mgr.stop()

    asyncio.run(scenario())


def test_mockfish_declares_stockfish_options(tmp_path):
    async def scenario():
        mgr = EngineManager(MOCK_CMD)
        await mgr.start()
        try:
            assert mgr.elo_min == 1320
            assert mgr.elo_max == 3190
        finally:
            await mgr.stop()

    asyncio.run(scenario())


@pytest.mark.skipif(not SF_BINARIES, reason="no Stockfish binary bundled")
def test_stockfish_real_engine():
    async def scenario():
        mgr = EngineManager([SF_BINARIES[0]])
        await mgr.start()
        try:
            assert not mgr.is_mock
            assert "Stockfish" in mgr.id_name
            assert mgr.elo_min == 1320 and mgr.elo_max == 3190
            # mate in 1: Rh8#
            board = chess.Board("k7/8/1K6/8/8/8/8/7R w - - 0 1")
            res = await mgr.play_move(board, 10)
            assert res["move"] == chess.Move.from_uci("h1h8")
            info = await mgr.analyse(chess.Board(), time_s=0.3, depth=12)
            assert isinstance(info["cp"], int)
            assert chess.Move.from_uci(info["pv_uci"][0]) in chess.Board().legal_moves
        finally:
            await mgr.stop()

    asyncio.run(scenario())
