"""Post-game analysis job (DESIGN.md §9).

Scores every position (start + after each ply) with the analyzer engine,
storing white-POV evals per ply and the engine's best alternative for each
played move — then classifies each move (best/good/?!/?/??) and records an
engine-grounded explanation: the better line (the PV before the move), the
punishment line (the PV after it), and a human "why" sentence from
backend/coach.py. One analysis at a time (2-vCPU host); the client polls
`analysis_status` / `analysis_progress` via the normal state endpoint.
"""
from __future__ import annotations

import asyncio
import logging

import chess

from . import config
from . import coach
from .game import GameError

log = logging.getLogger("chessbuddy.analysis")


class AnalysisRunner:
    def __init__(self, store, engines):
        self.store = store
        self.engines = engines
        self._lock = asyncio.Lock()  # one job globally
        self._task: asyncio.Task | None = None

    def start(self, game_id: str) -> dict:
        game = self.store.get_game(game_id)
        if game is None:
            raise GameError("game not found", status=404)
        if game["status"] != "finished":
            raise GameError("analysis is available after the game is over", status=409)
        if game["analysis_status"] == "running":
            raise GameError("analysis already running", status=409)
        if self._task is not None and not self._task.done():
            raise GameError("another analysis is running, try again shortly", status=409)
        if game["mode"] == "replay" and game["analysis_status"] == "done":
            raise GameError("already analyzed", status=409)
        self.store.update_game(
            game_id, analysis_status="running", analysis_progress=0.0
        )
        self._task = asyncio.get_running_loop().create_task(self._run(game_id))
        return {"status": "running"}

    async def _run(self, game_id: str) -> None:
        async with self._lock:
            try:
                moves = self.store.moves(game_id)
                board = chess.Board()
                total = len(moves) + 1
                prev_info: dict | None = None   # verdict of position i-1
                prev_board: chess.Board | None = None
                for i in range(total):
                    info = await self.engines.analyse(
                        board,
                        time_s=config.ANALYSIS_TIME_S,
                        depth=config.ANALYSIS_DEPTH,
                    )
                    if i == 0:
                        self.store.update_game(
                            game_id,
                            start_eval_cp=info["cp"],
                            start_eval_mate=info["mate"],
                        )
                    else:
                        self.store.set_move_fields(
                            game_id, i, eval_cp=info["cp"], eval_mate=info["mate"]
                        )
                        # quality + "why" for the move that led here: the PV
                        # of the position before it is the better line, the
                        # PV of this position is the opponent's punishment
                        if prev_info is not None and prev_board is not None:
                            played = chess.Move.from_uci(moves[i - 1]["uci"])
                            note = coach.explain_move(
                                prev_board, played, board, prev_info, info
                            )
                            if note["quality"] is not None:
                                self.store.set_move_fields(game_id, i, **note)
                    # best move at position i = best alternative for ply i+1
                    if i < len(moves) and info["best"]:
                        self.store.set_move_fields(
                            game_id, i + 1, best_move=info["best"]
                        )
                    if i < len(moves):
                        prev_info, prev_board = info, board.copy()
                        board.push_uci(moves[i]["uci"])
                    else:
                        prev_info, prev_board = None, None
                    self.store.update_game(
                        game_id, analysis_progress=round((i + 1) / total, 3)
                    )
                self.store.update_game(
                    game_id, analysis_status="done", analysis_progress=1.0
                )
                log.info("analysis of %s done (%d positions)", game_id, total)
            except Exception:
                log.exception("analysis of %s failed", game_id)
                self.store.update_game(
                    game_id, analysis_status="failed", analysis_progress=0.0
                )
