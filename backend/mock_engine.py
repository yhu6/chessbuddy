#!/usr/bin/env python3
"""MockFish — ChessBuddy's fallback UCI engine (DESIGN.md D5).

Speaks the real UCI protocol over stdio so the app has exactly ONE engine
interface: the server spawns Stockfish or this script, nothing else changes.
Guarantees:
  - deterministic move choice per (position, effective level) -> stable tests
  - answers `go` with `info ... score cp ...` lines so hints and the
    post-game analysis work without Stockfish
  - declares the same strength options as Stockfish (Skill Level,
    UCI_LimitStrength, UCI_Elo) so difficulty configuration is shared code
"""
from __future__ import annotations

import random
import sys
import time

import chess

PIECE_CP = {
    chess.PAWN: 100,
    chess.KNIGHT: 300,
    chess.BISHOP: 310,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 0,
}


def material_cp(board: chess.Board) -> int:
    """Static material eval, white POV (centipawns)."""
    score = 0
    for piece_type, value in PIECE_CP.items():
        score += value * len(board.pieces(piece_type, chess.WHITE))
        score -= value * len(board.pieces(piece_type, chess.BLACK))
    if board.is_check():
        # small tempo/king-safety term so lines are not perfectly flat
        score += 20 if board.turn == chess.BLACK else -20
    return score


def effective_level(opts: dict) -> int:
    """Map UCI options to a 0..20 skill scale (mirrors Stockfish semantics)."""
    if opts.get("UCI_LimitStrength"):
        elo = int(opts.get("UCI_Elo", 1500))
        return max(0, min(20, round((elo - 1320) / (3190 - 1320) * 20)))
    return max(0, min(20, int(opts.get("Skill Level", 20))))


def choose_move(board: chess.Board, level: int) -> chess.Move | None:
    """Tiered, deterministic policy."""
    legal = list(board.legal_moves)
    if not legal:
        return None
    rng = random.Random(f"{board.fen()}|{level}")

    def gain(move: chess.Move) -> int:
        """Immediate material gain of the move (captures incl. en passant)."""
        if board.is_en_passant(move):
            return PIECE_CP[chess.PAWN]
        target = board.piece_at(move.to_square)
        return PIECE_CP[target.piece_type] if target else 0

    if level <= 3:  # beginner: random legal move
        return rng.choice(legal)

    if level <= 7:  # capture-greedy, random among ties
        best = max(gain(m) for m in legal)
        pool = [m for m in legal if gain(m) >= best - 10]
        return rng.choice(pool)

    def eval_after(move: chess.Move) -> int:
        """Material from the mover's POV, one ply deeper for level 10+."""
        mover_is_white = board.turn == chess.WHITE
        board.push(move)
        try:
            if board.is_checkmate():
                return 100000
            pov = material_cp(board) * (1 if mover_is_white else -1)
            if level >= 10:
                replies = list(board.legal_moves)
                if replies:
                    pov -= max(gain(r) for r in replies)
            return pov
        finally:
            board.pop()

    scored = [(eval_after(m), m) for m in legal]
    best = max(s for s, _ in scored)
    pool = [m for s, m in scored if s >= best - 30]
    return rng.choice(pool)


class MockUci:
    def __init__(self) -> None:
        self.opts: dict[str, object] = {
            "Skill Level": 20,
            "UCI_LimitStrength": False,
            "UCI_Elo": 2850,
        }
        self.board = chess.Board()

    # ---- UCI option table -------------------------------------------------
    OPTIONS = (
        "option name Threads type spin default 1 min 1 max 1024",
        "option name Hash type spin default 16 min 1 max 33554432",
        "option name MultiPV type spin default 1 min 1 max 16",
        "option name Skill Level type spin default 20 min 0 max 20",
        "option name UCI_LimitStrength type check default false",
        "option name UCI_Elo type spin default 2850 min 1320 max 3190",
    )

    # ---- command handling --------------------------------------------------
    def line(self, text: str) -> list[str]:
        out: list[str] = []
        tokens = text.strip().split()
        if not tokens:
            return out
        cmd, rest = tokens[0], tokens[1:]

        if cmd == "uci":
            out.append("id name MockFish 1.0 (ChessBuddy fallback engine)")
            out.append("id author ChessBuddy")
            out.extend(self.OPTIONS)
            out.append("uciok")

        elif cmd == "isready":
            out.append("readyok")

        elif cmd == "ucinewgame":
            self.board = chess.Board()

        elif cmd == "setoption":
            # setoption name <name> [value <x>]
            rest = rest[:]
            if rest and rest[0] == "name":
                rest = rest[1:]
            value = None
            if "value" in rest:
                i = rest.index("value")
                name = " ".join(rest[:i])
                value = " ".join(rest[i + 1 :])
            else:
                name = " ".join(rest)
            if value is not None:
                if value.lower() in ("true", "false"):
                    value = value.lower() == "true"
                elif value.lstrip("-").isdigit():
                    value = int(value)
            if name in self.opts or name in {"Threads", "Hash", "MultiPV"}:
                self.opts[name] = value

        elif cmd == "position":
            if rest and rest[0] == "startpos":
                self.board = chess.Board()
                rest = rest[1:]
            elif rest and rest[0] == "fen":
                fen_parts = []
                i = 1
                while i < len(rest) and rest[i] != "moves":
                    fen_parts.append(rest[i])
                    i += 1
                try:
                    self.board = chess.Board(" ".join(fen_parts))
                except ValueError:
                    self.board = chess.Board()
                rest = rest[i:]
            if rest and rest[0] == "moves":
                for uci in rest[1:]:
                    try:
                        self.board.push_uci(uci)
                    except ValueError:
                        pass  # ignore malformed history

        elif cmd == "go":
            movetime = None
            depth = None
            i = 0
            while i < len(rest):
                tok = rest[i]
                if tok == "movetime" and i + 1 < len(rest):
                    movetime = int(rest[i + 1])
                    i += 2
                elif tok == "depth" and i + 1 < len(rest):
                    depth = int(rest[i + 1])
                    i += 2
                else:
                    i += 1
            # behave like a real engine: take roughly the requested think
            # time (capped so tests stay fast) before answering
            delay_ms = min(movetime, 250) if movetime else 30
            time.sleep(delay_ms / 1000.0)
            out.extend(self._go(depth or 6))

        elif cmd == "stop":
            # computation is synchronous; nothing pending
            pass

        elif cmd == "quit":
            raise SystemExit(0)

        return out

    def _go(self, depth: int) -> list[str]:
        board = self.board
        level = effective_level(self.opts)
        move = choose_move(board, level)
        if move is None:
            # no legal move: checkmate or stalemate from the mover's POV
            if board.is_checkmate():
                return ["info depth 0 score mate 0", "bestmove (none)"]
            return ["info depth 0 score cp 0", "bestmove (none)"]

        # a short deterministic PV: both sides keep playing the policy
        pv = self._pv_line(board, move, 3)
        out: list[str] = []
        sim = board.copy()
        for uci in pv:
            sim.push_uci(uci)
        if sim.is_checkmate() and len(pv) % 2 == 1:
            # the mover delivered the mating move of the line
            out.append(
                f"info depth {max(1, depth)} score mate {(len(pv) + 1) // 2} pv {' '.join(pv)}"
            )
        else:
            # static material eval at the end of the line (mover POV)
            cp_white = material_cp(sim)
            cp_stm = cp_white if board.turn == chess.WHITE else -cp_white
            out.append(
                f"info depth {max(1, depth)} score cp {cp_stm} pv {' '.join(pv)}"
            )
        out.append(f"bestmove {move.uci()}")
        return out

    def _pv_line(self, board: chess.Board, first: chess.Move, n: int) -> list[str]:
        """n-ply continuation in which both sides play the policy."""
        moves = [first.uci()]
        b = board.copy()
        b.push(first)
        for _ in range(n - 1):
            if b.is_checkmate() or b.is_stalemate() or b.is_insufficient_material():
                break
            m = choose_move(b, effective_level(self.opts))
            if m is None:
                break
            moves.append(m.uci())
            b.push(m)
        return moves


def main() -> None:
    engine = MockUci()
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            for line in engine.line(raw):
                print(line, flush=True)
        except SystemExit:
            return


if __name__ == "__main__":
    main()
