"""EngineManager — UCI subprocess pool + analyzer (DESIGN.md §6.1).

One engine interface only: a UCI binary (Stockfish, or backend/mock_engine.py
as MockFish fallback). Play engines are leased per AI game; a single analyzer
serves hints and post-game analysis, guarded by a lock (2-vCPU host).
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time

import chess
import chess.engine

from . import config
from .difficulty import level_limits, level_options

log = logging.getLogger("chessbuddy.engine")


class EngineError(RuntimeError):
    pass


class EngineManager:
    def __init__(self, command: list[str] | None = None, pool_size: int | None = None):
        if command is None:
            command, is_mock = config.engine_command()
        else:
            is_mock = "mock_engine" in command[-1]
        self.command = command
        self.is_mock = is_mock
        self.pool_size = pool_size or config.ENGINE_POOL_SIZE
        self.id_name = "unknown"
        self.elo_min = 1320
        self.elo_max = 3190
        self._analyzer: chess.engine.UciProtocol | None = None
        self._analyzer_lock = asyncio.Lock()
        self._pool: asyncio.Queue[chess.engine.UciProtocol] = asyncio.Queue()
        self._spawned = 0

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        try:
            self._analyzer = await self._spawn()
        except Exception as exc:  # pragma: no cover - defensive fallback
            log.warning("engine %s failed to start (%s); falling back to MockFish", self.command, exc)
            self.command = [sys.executable, str(config.MOCK_ENGINE)]
            self.is_mock = True
            self._analyzer = await self._spawn()
        self.id_name = self._analyzer.id.get("name", "unknown")
        elo = self._analyzer.options.get("UCI_Elo")
        if elo is not None:
            self.elo_min = int(elo.min or 1320)
            self.elo_max = int(elo.max or 3190)
        log.info("engine ready: %s (mock=%s, elo %d..%d)", self.id_name, self.is_mock, self.elo_min, self.elo_max)

    async def _spawn(self) -> chess.engine.UciProtocol:
        _, eng = await chess.engine.popen_uci(self.command)
        await eng.configure({"Threads": 1, "Hash": 16})
        return eng

    async def stop(self) -> None:
        engines: list[chess.engine.UciProtocol] = []
        if self._analyzer:
            engines.append(self._analyzer)
        while not self._pool.empty():
            engines.append(self._pool.get_nowait())
        for eng in engines:
            try:
                await eng.quit()
            except Exception:  # pragma: no cover
                pass
        self._analyzer = None
        self._spawned = 0

    # ------------------------------------------------------------ play pool
    async def _lease(self, timeout_s: float = 5.0) -> chess.engine.UciProtocol:
        if self._pool.empty() and self._spawned < self.pool_size:
            eng = await self._spawn()
            self._spawned += 1
            return eng
        try:
            return await asyncio.wait_for(self._pool.get(), timeout_s)
        except asyncio.TimeoutError:
            raise EngineError("engine pool busy — try again shortly") from None

    def _release(self, eng: chess.engine.UciProtocol) -> None:
        self._pool.put_nowait(eng)

    async def play_move(self, board: chess.Board, level: int) -> dict:
        """Ask a play engine for its move. Returns move/took_ms/cp/depth."""
        opts = level_options(level, self.elo_min, self.elo_max)
        limits = level_limits(level)
        eng = await self._lease()
        try:
            await eng.configure(opts)
            t0 = time.perf_counter()
            result = await eng.play(board, limits)
            took_ms = int((time.perf_counter() - t0) * 1000)
            info = result.info or {}
            cp = None
            depth = info.get("depth")
            score = info.get("score")
            if score is not None:
                try:
                    cp = score.white().score(mate_score=100000)
                except Exception:
                    cp = None
            return {
                "move": result.move,
                "took_ms": took_ms,
                "cp": cp,
                "depth": depth,
                "engine": self.id_name,
            }
        finally:
            self._release(eng)

    # ------------------------------------------------------------ analyzer
    async def analyse(self, board: chess.Board, time_s: float | None = None, depth: int | None = None) -> dict:
        """Analyse `board`. Returns white-POV score, PV, best move.

        cp: int (white POV, mates encoded with mate_score=100000)
        mate: int | None (white POV: >0 white mates in N, <0 black mates)
        """
        if self._analyzer is None:
            raise EngineError("engine not started")
        limit = chess.engine.Limit(time=time_s, depth=depth)
        async with self._analyzer_lock:
            info = await self._analyzer.analyse(board, limit)
        return self._info_to_dict(board, info)

    def _info_to_dict(self, board: chess.Board, info: dict) -> dict:
        score = info.get("score")
        pv: list[chess.Move] = list(info.get("pv") or [])
        cp = None
        mate = None
        if score is not None:
            pov_white = score.white()
            mate = pov_white.mate() if hasattr(pov_white, "mate") else None
            cp = pov_white.score(mate_score=100000)
        pv_uci = [m.uci() for m in pv]
        pv_san: list[str] = []
        b = board.copy()
        for m in pv:
            try:
                pv_san.append(b.san(m))
                b.push(m)
            except Exception:
                break
        return {
            "cp": cp,
            "mate": mate,
            "depth": info.get("depth"),
            "best": pv_uci[0] if pv_uci else None,
            "pv_uci": pv_uci,
            "pv_san": pv_san,
        }

    # ------------------------------------------------------------ health
    def health(self) -> dict:
        return {
            "engine": self.id_name,
            "mock": self.is_mock,
            "elo_min": self.elo_min,
            "elo_max": self.elo_max,
            "pool_size": self.pool_size,
        }
