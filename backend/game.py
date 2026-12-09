"""Authoritative game state machine (DESIGN.md §5, §8).

All rules, clocks, adjudication, and takebacks live here. The board is always
rebuilt from the persisted move list (stateless server, restart-proof), and
every mutation happens under a per-game asyncio lock so online races
(double-move, move-during-resign) are impossible.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import time

import chess

from . import config
from .difficulty import level_label

log = logging.getLogger("chessbuddy.game")

TC_MIN_BASE_S = 15
TC_MAX_BASE_S = 3 * 3600
TC_MIN_INC_S = 0
TC_MAX_INC_S = 60

HINT_RATE_LIMIT = 6  # per game per 60s
MOVE_RATE_LIMIT = 40

DRAW_RESULT = "1/2-1/2"


class GameError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def board_of(moves: list[dict]) -> chess.Board:
    board = chess.Board()
    for m in moves:
        board.push_uci(m["uci"])
    return board


def turn_of(n_plies: int) -> str:
    return "white" if n_plies % 2 == 0 else "black"


def other(color: str) -> str:
    return "black" if color == "white" else "white"


def mover_of(ply: int) -> str:
    """Color that made move `ply` (1-based)."""
    return turn_of(ply - 1)


def outcome_of(board: chess.Board, mover_color: str) -> tuple[str, str] | None:
    """(result, reason) if the game just ended, else None."""
    if board.is_checkmate():
        return ("1-0" if mover_color == "white" else "0-1"), "checkmate"
    if board.is_stalemate():
        return DRAW_RESULT, "stalemate"
    if board.is_insufficient_material():
        return DRAW_RESULT, "insufficient material"
    if board.is_fivefold_repetition():
        return DRAW_RESULT, "fivefold repetition"
    if board.is_seventyfive_moves():
        return DRAW_RESULT, "75-move rule"
    if board.is_repetition(3):
        return DRAW_RESULT, "threefold repetition"
    if board.is_fifty_moves():
        return DRAW_RESULT, "50-move rule"
    return None


class GameService:
    def __init__(self, store, engines, hub):
        self.store = store
        self.engines = engines
        self.hub = hub
        self._locks: dict[str, asyncio.Lock] = {}
        self._pending: set[asyncio.Task] = set()
        self._thinking: set[str] = set()
        self._hint_times: dict[str, collections.deque] = collections.defaultdict(collections.deque)
        self._move_times: dict[str, collections.deque] = collections.defaultdict(collections.deque)

    # ------------------------------------------------------------ plumbing
    def _lock(self, game_id: str) -> asyncio.Lock:
        return self._locks.setdefault(game_id, asyncio.Lock())

    def _require(self, game_id: str) -> dict:
        game = self.store.get_game(game_id)
        if game is None:
            raise GameError("game not found", status=404)
        return game

    def _engine_color(self, game: dict) -> str:
        return other(game["human_color"])

    def _engine_name(self, level: int) -> str:
        short = (self.engines.id_name or "Engine").split()[0]
        return f"{short} L{level}"

    async def _broadcast(self, game_id: str, payload: dict) -> None:
        try:
            await self.hub.broadcast(game_id, payload)
        except Exception:  # pragma: no cover
            log.exception("broadcast failed for %s", game_id)

    async def wait_pending(self) -> None:
        """Test helper: drain scheduled engine moves."""
        while self._pending:
            tasks = list(self._pending)
            await asyncio.gather(*tasks, return_exceptions=True)

    def _rate_limited(self, table: dict, game_id: str, limit: int) -> bool:
        now = time.time()
        dq = table[game_id]
        while dq and now - dq[0] > 60:
            dq.popleft()
        if len(dq) >= limit:
            return True
        dq.append(now)
        return False

    # ------------------------------------------------------------ snapshots
    def state(self, game_id: str) -> dict:
        game = self._require(game_id)
        moves = self.store.moves(game_id)
        board = board_of(moves)
        turn = turn_of(len(moves))
        active = game["status"] == "active"
        game_public = {
            k: game[k]
            for k in (
                "id", "mode", "status", "result", "termination", "reason",
                "white_name", "black_name", "human_color", "engine_level",
                "assist_allowed", "tc_base_s", "tc_inc_s", "white_ms",
                "black_ms", "turn_started_ms", "paused", "pause_requested_by",
                "takebacks", "analysis_status", "analysis_progress",
                "start_eval_cp", "start_eval_mate", "created_ms", "updated_ms",
            )
        }
        clocks = None
        if game["tc_base_s"] is not None:
            clocks = {
                "white_ms": game["white_ms"],
                "black_ms": game["black_ms"],
                "turn_started_ms": game["turn_started_ms"],
                "paused": bool(game["paused"]),
                "pause_requested_by": game["pause_requested_by"],
                "running": turn if active and not game["paused"] else None,
            }
        check_square = None
        if board.is_check() and active:
            king = board.king(board.turn)
            if king is not None:
                check_square = chess.square_name(king)
        return {
            "game": game_public,
            "moves": [
                {
                    k: m[k]
                    for k in ("ply", "uci", "san", "fen_after", "clk_ms",
                              "hint_used", "eval_cp", "eval_mate", "best_move",
                              "quality", "loss_cp", "best_san", "best_line_san",
                              "refut_uci", "refut_san", "refut_line_san", "why",
                              "took_ms")
                }
                for m in moves
            ],
            "fen": board.fen(),
            "turn": turn,
            "legal": [m.uci() for m in board.legal_moves] if active else [],
            "in_check": board.is_check() and active,
            "check_square": check_square,
            "last_move": moves[-1]["uci"] if moves else None,
            "engine_thinking": game_id in self._thinking,
            "level_label": level_label(game["engine_level"], self.engines.elo_min, self.engines.elo_max)
            if game["engine_level"] else None,
            "clocks": clocks,
        }

    async def _broadcast_state(self, game_id: str, reason: str, **extra) -> dict:
        st = self.state(game_id)
        payload = {"type": "state", "reason": reason, "state": st}
        payload.update(extra)
        await self._broadcast(game_id, payload)
        return st

    # ------------------------------------------------------------ creation
    async def new_game(
        self,
        *,
        mode: str,
        human_color: str = "white",
        level: int | None = None,
        tc: dict | None = None,
        assist: bool = False,
        white_name: str | None = None,
        black_name: str | None = None,
    ) -> dict:
        if mode not in ("engine", "hotseat", "online"):
            raise GameError("mode must be engine, hotseat or online", status=422)
        if human_color not in ("white", "black"):
            raise GameError("human_color must be white or black", status=422)
        if mode == "engine":
            if not isinstance(level, int) or not 1 <= level <= 10:
                raise GameError("level must be 1..10 in engine mode", status=422)
            level = int(level)
        else:
            level = None
        base_s = inc_s = None
        if tc is not None:
            try:
                base_s = int(tc["base_s"])
                inc_s = int(tc.get("inc_s", 0))
            except (KeyError, TypeError, ValueError):
                raise GameError("tc must be {base_s, inc_s}", status=422) from None
            if not TC_MIN_BASE_S <= base_s <= TC_MAX_BASE_S:
                raise GameError(f"base must be {TC_MIN_BASE_S}..{TC_MAX_BASE_S}s", status=422)
            if not TC_MIN_INC_S <= inc_s <= TC_MAX_INC_S:
                raise GameError(f"increment must be 0..{TC_MAX_INC_S}s", status=422)

        game_id = self.store.new_id()
        if white_name is None or black_name is None:
            if mode == "engine":
                engine_name = self._engine_name(level)
                human_name = "Player"
                white_name = white_name or (human_name if human_color == "white" else engine_name)
                black_name = black_name or (human_name if human_color == "black" else engine_name)
            else:
                white_name = white_name or "White"
                black_name = black_name or "Black"
        now_ms = int(time.time() * 1000)
        game = self.store.create_game(
            id=game_id,
            mode=mode,
            status="active",
            human_color=None if mode == "hotseat" else human_color,
            engine_level=level,
            assist_allowed=1 if (assist and mode == "online") else 0,
            tc_base_s=base_s,
            tc_inc_s=inc_s,
            white_ms=base_s * 1000 if base_s else None,
            black_ms=base_s * 1000 if base_s else None,
            turn_started_ms=now_ms if base_s else None,
            white_name=str(white_name)[:60],
            black_name=str(black_name)[:60],
            token_white=self.store.new_token(),
            token_black=self.store.new_token(),
        )
        if mode == "engine" and human_color == "black":
            self._schedule_engine_move(game_id)
        return game

    # ------------------------------------------------------------ moves
    def _check_token(self, game: dict, token: str | None, turn: str) -> None:
        if not token:
            raise GameError("token required", status=403)
        if game["mode"] == "online":
            if token != game[f"token_{turn}"]:
                raise GameError("not your seat", status=403)
        else:
            if token not in (game["token_white"], game["token_black"]):
                raise GameError("invalid token", status=403)

    def seat_of(self, game: dict, token: str | None) -> str | None:
        if not token:
            return None
        if token == game["token_white"]:
            return "white"
        if token == game["token_black"]:
            return "black"
        return None

    async def apply_move(self, game_id: str, token: str | None, *, uci: str | None = None, san: str | None = None) -> dict:
        async with self._lock(game_id):
            game = self._require(game_id)
            if game["status"] != "active":
                raise GameError("game is over")
            moves = self.store.moves(game_id)
            board = board_of(moves)
            turn = turn_of(len(moves))
            if game["mode"] == "engine" and turn == self._engine_color(game):
                raise GameError("it is the engine's turn")
            self._check_token(game, token, turn)
            if self._rate_limited(self._move_times, game_id, MOVE_RATE_LIMIT):
                raise GameError("too many moves — slow down", status=429)
            try:
                if uci:
                    move = board.parse_uci(uci)
                elif san:
                    move = board.parse_san(san)
                else:
                    raise GameError("provide uci or san", status=422)
            except ValueError as exc:
                raise GameError(f"illegal move: {exc}", status=409) from None
            return await self._apply(game, moves, board, turn, move)

    async def _apply(
        self,
        game: dict,
        moves: list[dict],
        board: chess.Board,
        turn: str,
        move: chess.Move,
        *,
        took_ms: int | None = None,
        engine_info: dict | None = None,
    ) -> dict:
        game_id = game["id"]
        if game["status"] != "active":
            raise GameError("game is over")
        if game["paused"]:
            raise GameError("game is paused")

        san = board.san(move)

        # --- server-authoritative clock settlement (DESIGN.md §8) ---
        clk_ms = None
        settled_ms = None
        if game["tc_base_s"] is not None:
            now_ms = int(time.time() * 1000)
            started = game["turn_started_ms"]
            elapsed = max(0, now_ms - started) if started else 0
            mover_ms = game[f"{turn}_ms"] - elapsed
            if mover_ms <= 0:
                # flagged while trying to move: adjudicate timeout now
                return await self._timeout(game, board, turn)
            mover_ms += game["tc_inc_s"] * 1000
            clk_ms = mover_ms
            settled_ms = elapsed if took_ms is None else took_ms
            self.store.update_game(
                game_id, **{f"{turn}_ms": mover_ms, "turn_started_ms": now_ms}
            )

        board.push(move)
        ply = len(moves) + 1
        hint_used = 1 if game["hint_ply"] == ply else 0

        self.store.append_move(
            game_id,
            ply,
            move.uci(),
            san,
            board.fen(),
            clk_ms=clk_ms,
            hint_used=hint_used,
            took_ms=settled_ms,
        )
        updates: dict = {}
        if hint_used:
            updates["hint_ply"] = None
        if updates:
            self.store.update_game(game_id, **updates)

        end = outcome_of(board, turn)
        if end:
            result, reason = end
            self._finalize(game, result, "normal", reason)
            await self._broadcast_state(
                game_id, "game_over", san=san, uci=move.uci(), ply=ply,
                result=result, termination="normal", reason_text=reason,
            )
            return {"type": "game_over", "result": result, "reason": reason}

        if game["mode"] == "engine" and turn_of(ply) == self._engine_color(game):
            self._schedule_engine_move(game_id)

        extra = {"san": san, "uci": move.uci(), "ply": ply, "mover": turn}
        if engine_info:
            extra["engine_eval_cp"] = engine_info.get("cp")
            extra["engine_depth"] = engine_info.get("depth")
            extra["engine_took_ms"] = engine_info.get("took_ms")
        st = await self._broadcast_state(game_id, "move", **extra)
        return {"type": "move", "san": san, "uci": move.uci(), "ply": ply, "state": st}

    # ------------------------------------------------------------ engine
    def _schedule_engine_move(self, game_id: str) -> None:
        task = asyncio.get_running_loop().create_task(self._engine_move(game_id))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _engine_move(self, game_id: str) -> None:
        async with self._lock(game_id):
            game = self._require(game_id)
            moves = self.store.moves(game_id)
            if game["status"] != "active" or game["mode"] != "engine":
                return
            board = board_of(moves)
            if turn_of(len(moves)) != self._engine_color(game) or game["paused"]:
                return
            expected_ply = len(moves) + 1
            self._thinking.add(game_id)

        await self._broadcast(game_id, {"type": "engine", "thinking": True})
        try:
            result = await self.engines.play_move(board, game["engine_level"])
            if result["move"] is None:
                log.error("engine returned no move for %s", game_id)
                return
            async with self._lock(game_id):
                game = self._require(game_id)
                moves = self.store.moves(game_id)
                if (
                    game["status"] != "active"
                    or game["paused"]
                    or len(moves) + 1 != expected_ply
                ):
                    return  # state changed under us (resign/pause/flag) — discard
                await self._apply(
                    game, moves, board_of(moves), turn_of(len(moves)),
                    result["move"], took_ms=result["took_ms"], engine_info=result,
                )
        finally:
            self._thinking.discard(game_id)
            await self._broadcast(game_id, {"type": "engine", "thinking": False})

    # ------------------------------------------------------------ hint
    async def hint(self, game_id: str, token: str | None) -> dict:
        game = self._require(game_id)
        moves = self.store.moves(game_id)
        if game["status"] != "active":
            raise GameError("game is over")
        if game["mode"] == "online" and not game["assist_allowed"]:
            raise GameError("hints are disabled in this game", status=403)
        seat = self.seat_of(game, token)
        if seat is None:
            raise GameError("hints are for players only", status=403)
        turn = turn_of(len(moves))
        if game["mode"] == "engine" and turn == self._engine_color(game):
            raise GameError("wait for the engine's move")
        if self._rate_limited(self._hint_times, game_id, HINT_RATE_LIMIT):
            raise GameError("hint limit reached (6/min)", status=429)

        board = board_of(moves)
        info = await self.engines.analyse(
            board, time_s=config.HINT_TIME_S, depth=config.HINT_DEPTH
        )
        san = None
        if info["best"]:
            best_move = chess.Move.from_uci(info["best"])
            if best_move in board.legal_moves:
                san = board.san(best_move)
        self.store.update_game(game_id, hint_ply=len(moves) + 1)
        return {
            "san": san,
            "uci": info["best"],
            "eval_cp": info["cp"],
            "mate": info["mate"],
            "pv_san": info["pv_san"][:5],
            "depth": info["depth"],
            "engine": self.engines.id_name,
        }

    # ------------------------------------------------------------ takeback
    async def takeback(self, game_id: str, token: str | None) -> dict:
        async with self._lock(game_id):
            game = self._require(game_id)
            if game["status"] != "active":
                raise GameError("game is over")
            if game["mode"] == "online":
                raise GameError("takeback is not available in online games")
            self._check_token(game, token, turn_of(len(self.store.moves(game_id))))
            if game_id in self._thinking:
                raise GameError("engine is thinking — wait for its move")
            moves = self.store.moves(game_id)
            n = len(moves)
            if game["mode"] == "engine":
                human = game["human_color"]
                # parity tells us whose ply is last: white moves on odd plies
                last_was_human = (n % 2 == 1) if human == "white" else (n % 2 == 0)
                if n == 0 or (human == "black" and n <= 1):
                    raise GameError("nothing to take back")
                # undo the human's last move; also drop the engine's reply if
                # it has already been played
                keep = n - 1 if last_was_human else n - 2
                keep = max(keep, 0)
            else:  # hotseat: undo the last ply
                if n == 0:
                    raise GameError("nothing to take back")
                keep = n - 1

            self.store.truncate_moves(game_id, keep)
            # restore clocks from the remaining move list
            updates: dict = {"takebacks": (game["takebacks"] or 0) + 1, "hint_ply": None}
            if game["tc_base_s"] is not None:
                kept = self.store.moves(game_id)
                white_ms = game["tc_base_s"] * 1000
                black_ms = game["tc_base_s"] * 1000
                for m in kept:
                    if m["clk_ms"] is not None:
                        if mover_of(m["ply"]) == "white":
                            white_ms = m["clk_ms"]
                        else:
                            black_ms = m["clk_ms"]
                updates.update({
                    "white_ms": white_ms,
                    "black_ms": black_ms,
                    "turn_started_ms": int(time.time() * 1000),
                })
            self.store.update_game(game_id, **updates)

            # if it is now the engine's turn, let it move again
            game = self._require(game_id)
            if (
                game["mode"] == "engine"
                and game["status"] == "active"
                and turn_of(keep) == self._engine_color(game)
            ):
                self._schedule_engine_move(game_id)

            st = await self._broadcast_state(game_id, "takeback")
            return {"type": "takeback", "state": st}

    # ------------------------------------------------------------ resign
    async def resign(self, game_id: str, token: str | None, color: str) -> dict:
        async with self._lock(game_id):
            game = self._require(game_id)
            if game["status"] != "active":
                raise GameError("game is over")
            if color not in ("white", "black"):
                raise GameError("color must be white or black", status=422)
            seat = self.seat_of(game, token)
            if seat is None:
                raise GameError("invalid token", status=403)
            if game["mode"] == "online" and seat != color:
                raise GameError("you can only resign your own side", status=403)
            result = "0-1" if color == "white" else "1-0"
            self._finalize(game, result, "resignation", "resignation")
            st = await self._broadcast_state(
                game_id, "game_over", result=result,
                termination="resignation", reason_text="resignation",
            )
            return {"type": "game_over", "result": result, "state": st}

    # ------------------------------------------------------------ pause
    async def pause(self, game_id: str, token: str | None, resume: bool = False) -> dict:
        async with self._lock(game_id):
            game = self._require(game_id)
            if game["status"] != "active":
                raise GameError("game is over")
            if game["tc_base_s"] is None:
                raise GameError("this game has no clocks", status=422)
            seat = self.seat_of(game, token)
            if seat is None:
                raise GameError("players only", status=403)
            now_ms = int(time.time() * 1000)
            updates: dict = {}

            if resume:
                if not game["paused"]:
                    raise GameError("game is not paused")
                updates.update({"paused": 0, "pause_requested_by": None, "turn_started_ms": now_ms})
                self.store.update_game(game_id, **updates)
                self._maybe_resume_engine(game_id)
                st = await self._broadcast_state(game_id, "pause")
                return {"type": "pause", "paused": False, "state": st}

            if game["paused"]:
                st = self.state(game_id)
                return {"type": "pause", "paused": True, "state": st}

            if game["mode"] in ("engine", "hotseat"):
                self._settle_clock(game, now_ms)
                self.store.update_game(game_id, paused=1)
            else:  # online: mutual consent
                requester = game["pause_requested_by"]
                if requester is None:
                    self.store.update_game(game_id, pause_requested_by=seat)
                elif requester != seat:
                    self._settle_clock(game, now_ms)
                    self.store.update_game(
                        game_id, paused=1, pause_requested_by=None
                    )
                else:  # same player asks again -> cancel the request
                    self.store.update_game(game_id, pause_requested_by=None)

            st = await self._broadcast_state(game_id, "pause")
            return {"type": "pause", "state": st}

    def _settle_clock(self, game: dict, now_ms: int) -> None:
        """Deduct elapsed thinking time from the mover; stop the turn timer."""
        started = game["turn_started_ms"]
        if started is None:
            return
        turn = turn_of(len(self.store.moves(game["id"])))
        elapsed = max(0, now_ms - started)
        remaining = game[f"{turn}_ms"] - elapsed
        self.store.update_game(
            game["id"], **{f"{turn}_ms": remaining, "turn_started_ms": None}
        )

    def _maybe_resume_engine(self, game_id: str) -> None:
        game = self.store.get_game(game_id)
        if not game or game["mode"] != "engine" or game["status"] != "active":
            return
        moves = self.store.moves(game_id)
        if turn_of(len(moves)) == self._engine_color(game):
            self._schedule_engine_move(game_id)

    # ------------------------------------------------------------ timeouts
    async def _timeout(self, game: dict, board: chess.Board, flagged: str) -> dict:
        """Flag adjudication: loss on time unless the opponent cannot mate."""
        game_id = game["id"]
        opponent = other(flagged)
        opp_chess_color = chess.BLACK if opponent == "black" else chess.WHITE
        if board.has_insufficient_material(opp_chess_color):
            result = DRAW_RESULT
            reason = "timeout vs insufficient material"
        else:
            result = "1-0" if opponent == "white" else "0-1"
            reason = "timeout"
        self._finalize(game, result, "time forfeit", reason)
        st = await self._broadcast_state(
            game_id, "game_over", result=result,
            termination="time forfeit", reason_text=reason,
        )
        return {"type": "game_over", "result": result, "reason": reason, "state": st}

    async def sweep_clocks(self) -> list[str]:
        """1s sweeper: flag active timed games whose mover ran out (§8)."""
        flagged: list[str] = []
        now_ms = int(time.time() * 1000)
        for game in self.store.list_games(status="active", limit=500):
            if game["tc_base_s"] is None or game["paused"]:
                continue
            if game["turn_started_ms"] is None:
                continue
            turn = turn_of(len(self.store.moves(game["id"])))
            if game[f"{turn}_ms"] - (now_ms - game["turn_started_ms"]) > 0:
                continue
            async with self._lock(game["id"]):
                # re-validate under the lock: a move may have landed since
                fresh = self.store.get_game(game["id"])
                if (
                    not fresh
                    or fresh["status"] != "active"
                    or fresh["paused"]
                    or fresh["turn_started_ms"] is None
                ):
                    continue
                fresh_moves = self.store.moves(game["id"])
                fresh_turn = turn_of(len(fresh_moves))
                fresh_now = int(time.time() * 1000)
                if fresh[f"{fresh_turn}_ms"] - (fresh_now - fresh["turn_started_ms"]) > 0:
                    continue
                await self._timeout(fresh, board_of(fresh_moves), fresh_turn)
                flagged.append(game["id"])
        return flagged

    # ------------------------------------------------------------ finalize
    def _finalize(self, game: dict, result: str, termination: str, reason: str) -> None:
        if game["status"] != "active":
            return
        self.store.update_game(
            game["id"],
            status="finished",
            result=result,
            termination=termination,
            reason=reason,
            paused=0,
            pause_requested_by=None,
            turn_started_ms=None,
        )
