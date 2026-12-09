"""PGN recording: build, export, import (DESIGN.md §9).

The `moves` table is the source of truth; PGN is always derived from it, so
the two can never drift. Clock comments use the lichess-style [%clk] tag,
hint usage and post-game evals ride along as [%hint] / [%eval].
"""
from __future__ import annotations

import io
import time

import chess
import chess.pgn


def fmt_clk(ms: int) -> str:
    """h:mm:ss.cc, e.g. 0:04:59.68"""
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, cs = divmod(rem, 1000)
    return f"{h}:{m:02d}:{s:02d}.{cs // 10:02d}"


def fmt_eval(cp: int | None, mate: int | None) -> str:
    if mate is not None and mate != 0:
        return f"#{mate}"
    if mate == 0:
        return "#0"
    if cp is None:
        return ""
    return f"{cp / 100:+.2f}"


def _time_control_tag(base_s: int | None, inc_s: int | None) -> str:
    if base_s is None:
        return "-"
    return f"{base_s}+{inc_s or 0}"


# standard PGN numeric annotation glyphs: ?! = $6, ? = $2, ?? = $4
# ("best" gets no glyph — engine-top-choice is not a PGN annotation)
QUALITY_NAG = {"inaccuracy": 6, "mistake": 2, "blunder": 4}


def build_pgn(game: dict, moves: list[dict]) -> str:
    pgn_game = chess.pgn.Game()
    h = pgn_game.headers
    h["Event"] = f"ChessBuddy {game['mode']} game"
    h["Site"] = "ChessBuddy"
    h["Date"] = time.strftime("%Y.%m.%d", time.gmtime(game["created_ms"] / 1000))
    h["Round"] = "-"
    h["White"] = game["white_name"] or "White"
    h["Black"] = game["black_name"] or "Black"
    h["Result"] = game["result"] or "*"
    h["TimeControl"] = _time_control_tag(game["tc_base_s"], game["tc_inc_s"])
    if game["mode"] == "engine" and game["engine_level"]:
        label = "engine level %d" % game["engine_level"]
        h["Mode"] = "human-vs-engine"
        if game["human_color"] == "white":
            h["BlackElo"] = label
        else:
            h["WhiteElo"] = label
    elif game["mode"] == "hotseat":
        h["Mode"] = "hotseat"
    elif game["mode"] == "online":
        h["Mode"] = "online"
    else:
        h["Mode"] = "replay"
    if game["engine_level"]:
        h["EngineLevel"] = str(game["engine_level"])
    if game["termination"]:
        h["Termination"] = game["termination"]
    h["Annotator"] = "ChessBuddy"

    node = pgn_game
    for m in moves:
        move = chess.Move.from_uci(m["uci"])
        node = node.add_variation(move)
        if m.get("quality") in QUALITY_NAG:
            node.nags = {QUALITY_NAG[m["quality"]]}
        tags = []
        if m.get("why"):
            tags.append(m["why"])
        if m["clk_ms"] is not None:
            tags.append(f"[%clk {fmt_clk(m['clk_ms'])}]")
        if m["hint_used"]:
            tags.append(f"[%hint {m['san']}]")
        if m["eval_cp"] is not None or m["eval_mate"] is not None:
            ev = fmt_eval(m["eval_cp"], m["eval_mate"])
            if ev:
                tags.append(f"[%eval {ev}]")
        if tags:
            node.comments = [" ".join(tags)]

    return pgn_game.accept(chess.pgn.StringExporter(columns=None))


def import_pgn(text: str) -> tuple[dict, list[dict]]:
    """Parse and validate a PGN. Returns (headers, moves).

    Raises ValueError with a readable message on illegal/corrupt input.
    """
    try:
        parsed = chess.pgn.read_game(io.StringIO(text))
    except Exception as exc:
        raise ValueError(f"could not read PGN: {exc}") from None
    if parsed is None:
        raise ValueError("no game found in PGN")
    if parsed.errors:
        raise ValueError(f"invalid PGN: {parsed.errors[0]}")

    headers = dict(parsed.headers)
    board = parsed.board()
    if board.fen() != chess.STARTING_FEN and board.is_valid():
        # non-standard start accepted (e.g. puzzle positions)
        pass
    moves: list[dict] = []
    for move in parsed.mainline_moves():
        if move not in board.legal_moves:
            raise ValueError(f"illegal move in PGN at ply {len(moves) + 1}")
        san = board.san(move)
        board.push(move)
        moves.append({
            "ply": len(moves) + 1,
            "uci": move.uci(),
            "san": san,
            "fen_after": board.fen(),
        })
    if not moves:
        raise ValueError("PGN contains no moves")
    return headers, moves
