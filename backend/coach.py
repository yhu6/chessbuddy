"""Move-quality classification + engine-grounded explanations (DESIGN.md §9).

The analysis loop already scores the position before and after every move
and asks the engine for its best line at each point. This module turns those
two verdicts into the classic annotation (?!, ?, ??) and, more importantly,
into a human answer to "why was that bad?":

  - a forced mate the mover had and threw away, or one the move allowed
  - a piece hung along the engine's punishment line (the PV after the move)
  - material the engine's preferred line would have won
  - otherwise, a plain evaluation swing with the better move

Pure functions on python-chess boards + engine info dicts (the shape
EngineManager.analyse returns): deterministic and testable without Stockfish.
"""
from __future__ import annotations

import chess

BLUNDER_CP = 250
MISTAKE_CP = 100
INACCURACY_CP = 50

PV_WALK_PLIES = 8    # how deep we follow a PV looking for material swings
PV_STORE_PLIES = 6   # how much of a line we persist / show
PIECE_CP = {
    chess.PAWN: 100,
    chess.KNIGHT: 300,
    chess.BISHOP: 310,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 0,
}
PIECE_NAME = {
    chess.PAWN: "pawn",
    chess.KNIGHT: "knight",
    chess.BISHOP: "bishop",
    chess.ROOK: "rook",
    chess.QUEEN: "queen",
    chess.KING: "king",
}

QUALITY_GLYPH = {"best": "★", "good": "", "inaccuracy": "?!", "mistake": "?", "blunder": "??"}


# ----------------------------------------------------------------- helpers
def _mover_cp(info: dict, mover_white: bool) -> int | None:
    """White-POV engine score re-expressed from the mover's POV."""
    cp = info.get("cp")
    if cp is None:
        return None
    return cp if mover_white else -cp


def _mate_for(info: dict, for_white: bool) -> int | None:
    """Distance to mate for `for_white` in this position, else None.

    info["mate"] is white-POV: >0 white mates in N, <0 black mates in N.
    """
    m = info.get("mate")
    if m is None:
        return None
    if for_white and m > 0:
        return m
    if not for_white and m < 0:
        return -m
    return None


def _material(board: chess.Board, for_white: bool) -> int:
    score = 0
    for piece_type, value in PIECE_CP.items():
        score += value * len(board.pieces(piece_type, chess.WHITE))
        score -= value * len(board.pieces(piece_type, chess.BLACK))
    return score if for_white else -score


def _san(board: chess.Board, uci: str | None) -> str | None:
    if not uci:
        return None
    try:
        move = chess.Move.from_uci(uci)
        if move in board.legal_moves:
            return board.san(move)
    except ValueError:
        pass
    return None


def _line_san(board: chess.Board, pv_uci: list[str], limit: int = PV_STORE_PLIES) -> str:
    """SAN rendering of a UCI line from `board`, tolerant of bad input."""
    b = board.copy()
    sans: list[str] = []
    for uci in list(pv_uci)[:limit]:
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            break
        if move not in b.legal_moves:
            break
        sans.append(b.san(move))
        b.push(move)
    return " ".join(sans)


def _short(line: str, limit: int = 4) -> str:
    parts = line.split()
    return " ".join(parts[:limit])


def _fmt_cp(cp: int) -> str:
    """Mover-POV eval for display: +2.3 / -1.2 / #4 / #-3."""
    if cp >= 99_000:
        return f"#{100_000 - cp}"
    if cp <= -99_000:
        return f"#{100_000 + cp}"
    p = cp / 100
    return f"{p:+.1f}"


def _captured_piece(board: chess.Board, move: chess.Move) -> chess.Piece | None:
    """The piece `move` captures (en passant aware), before it is pushed."""
    if board.is_en_passant(move):
        return board.piece_at(move.to_square + (-8 if board.turn == chess.WHITE else 8))
    return board.piece_at(move.to_square)


def _swing_along_line(
    board: chess.Board, pv_uci: list[str], for_white: bool
) -> tuple[int, int, str, str] | None:
    """Walk a PV and find where material moves against/for `for_white`.

    Returns (ply_index, delta_at_end, san_of_trigger_move, square) where the
    trigger is the capture that starts the swing, or None if the walked line
    has no net swing >= 90cp. `delta_at_end` is the material change from the
    line's start to its end (positive = good for for_white), so temporary
    captures that get recaptured do not fire.
    """
    pv = list(pv_uci)[:PV_WALK_PLIES]
    if not pv:
        return None
    start = _material(board, for_white)
    b = board.copy()
    first_drop: tuple[int, str, str] | None = None  # (ply, san, square)
    first_gain: tuple[int, str, str] | None = None
    for i, uci in enumerate(pv):
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            break
        if move not in b.legal_moves:
            break
        captured = _captured_piece(b, move)
        san = b.san(move)
        b.push(move)
        if captured is None:
            continue
        delta = _material(b, for_white) - start
        if first_drop is None and delta <= -90:
            first_drop = (i, san, chess.square_name(move.to_square))
        if first_gain is None and delta >= 90:
            first_gain = (i, san, chess.square_name(move.to_square))
    end_delta = _material(b, for_white) - start
    if end_delta <= -90 and first_drop is not None:
        i, san, sq = first_drop
        return i, end_delta, san, sq
    if end_delta >= 90 and first_gain is not None:
        i, san, sq = first_gain
        return i, end_delta, san, sq
    return None


# ------------------------------------------------------------- classification
def classify(
    board_before: chess.Board,
    played: chess.Move,
    before: dict,
    after: dict,
) -> tuple[str | None, int | None]:
    """(quality, mover-POV centipawn loss) for the move just played.

    quality in {best, good, inaccuracy, mistake, blunder}; (None, None) when
    the engine verdicts are missing.
    """
    mover_white = board_before.turn == chess.WHITE
    before_cp = _mover_cp(before, mover_white)
    after_cp = _mover_cp(after, mover_white)
    if before_cp is None or after_cp is None:
        return None, None
    loss = before_cp - after_cp
    best = before.get("best")
    if best and best == played.uci():
        return "best", max(loss, 0)
    if loss >= BLUNDER_CP:
        return "blunder", loss
    if loss >= MISTAKE_CP:
        return "mistake", loss
    if loss >= INACCURACY_CP:
        return "inaccuracy", loss
    return "good", max(loss, 0)


# --------------------------------------------------------------- explanation
def explain_move(
    board_before: chess.Board,
    played: chess.Move,
    board_after: chess.Board,
    before: dict,
    after: dict,
) -> dict:
    """Quality + explanation for the move `played` (before/after = engine infos).

    The returned keys match the `moves` table columns; `why` is a short
    human sentence grounded in the engine's lines.
    """
    quality, loss = classify(board_before, played, before, after)

    best_uci = before.get("best")
    best_san = _san(board_before, best_uci)
    best_line_san = _line_san(board_before, before.get("pv_uci") or [])
    refut_pv = list(after.get("pv_uci") or [])
    refut_uci = refut_pv[0] if refut_pv else None
    refut_san = _san(board_after, refut_uci)
    refut_line_san = _line_san(board_after, refut_pv)

    why = None
    if quality is not None:
        why = _why(
            board_before, played, board_after, before, after,
            quality, best_san, best_line_san, refut_line_san,
        )

    return {
        "quality": quality,
        "loss_cp": loss,
        "why": why,
        "best_san": best_san,
        "best_line_san": best_line_san or None,
        "refut_uci": refut_uci,
        "refut_san": refut_san,
        "refut_line_san": refut_line_san or None,
    }


def _why(
    board_before: chess.Board,
    played: chess.Move,
    board_after: chess.Board,
    before: dict,
    after: dict,
    quality: str,
    best_san: str | None,
    best_line_san: str,
    refut_line_san: str,
) -> str | None:
    san = board_before.san(played)
    mover_white = board_before.turn == chess.WHITE

    if quality == "best":
        return "The engine's top choice."
    if quality == "good":
        return None  # nothing worth saying

    mate_before = _mate_for(before, mover_white)
    mate_mine_after = _mate_for(after, mover_white)
    mate_opp_after = _mate_for(after, not mover_white)

    # --- forced mates first: they trump everything ----------------------
    if mate_opp_after is not None:
        line = _short(refut_line_san)
        tail = f" ({line})" if line else ""
        if mate_before is not None:
            return (
                f"{san} throws away a forced mate in {mate_before} and allows one "
                f"in {mate_opp_after} for the opponent{tail}."
            )
        return f"{san} allows a forced mate in {mate_opp_after}{tail}."
    if mate_before is not None and mate_mine_after is None:
        line = _short(best_line_san)
        tail = f" ({line})" if line else ""
        return f"You had a forced mate in {mate_before}{tail} — {san} throws it away."

    # --- material: what the refutation wins / what we missed ------------
    opp_gain = _swing_along_line(board_after, after.get("pv_uci") or [], mover_white)
    if opp_gain is not None and opp_gain[1] <= -90:
        i, delta, cap_san, sq = opp_gain
        piece = _piece_lost(board_before, board_after, played, mover_white)
        if piece:
            return f"{san} hangs the {piece} on {sq} — {cap_san} wins it."
        line = _short(refut_line_san)
        tail = f" {line}" if line else ""
        return f"{san} loses material — the punishment runs{tail}."

    if best_san is not None:
        missed = _swing_along_line(
            board_before, before.get("pv_uci") or [], mover_white
        )
        if missed is not None and missed[1] >= 90:
            i, delta, cap_san, sq = missed
            piece = _piece_on_square_of_line(board_before, before.get("pv_uci") or [], i)
            line = _short(best_line_san)
            tail = f" ({line})" if line else ""
            if piece:
                return f"{san} misses the win of the {piece} on {sq} — {best_san}{tail} was strong."
            return f"{san} misses a material win — {best_san}{tail} was strong."

    # --- plain evaluation swing ------------------------------------------
    before_cp = _mover_cp(before, mover_white)
    after_cp = _mover_cp(after, mover_white)
    if before_cp is None or after_cp is None:
        return f"{san} is worse than the engine's choice." if best_san else f"{san} loses ground."
    better = f" Better was {best_san}." if best_san else ""
    return f"{san} drops the evaluation from {_fmt_cp(before_cp)} to {_fmt_cp(after_cp)}.{better}"


def _piece_lost(
    board_before: chess.Board,
    board_after: chess.Board,
    played: chess.Move,
    mover_white: bool,
) -> str | None:
    """Name of the piece the played move leaves en prise, if any.

    Checks every piece the mover still has after the move: is it attacked by
    the opponent and insufficiently defended (attackers of lower value, or
    more attackers than defenders)?
    """
    opp = chess.BLACK if mover_white else chess.WHITE
    me = chess.WHITE if mover_white else chess.BLACK
    for sq in board_after.pieces(chess.QUEEN, me) | board_after.pieces(chess.ROOK, me) | \
            board_after.pieces(chess.BISHOP, me) | board_after.pieces(chess.KNIGHT, me) | \
            board_after.pieces(chess.PAWN, me):
        attackers = board_after.attackers(opp, sq)
        if not attackers:
            continue
        defenders = board_after.attackers(me, sq)
        # safe if every attacker is met: fewer attackers than defenders, or
        # the cheapest attacker is worth more than what it would win
        piece_value = PIECE_CP[board_after.piece_type_at(sq)]
        cheapest_att = min((PIECE_CP[board_after.piece_type_at(a)] for a in attackers), default=0)
        if len(attackers) <= len(defenders) and (not attackers or cheapest_att >= piece_value):
            continue
        if len(attackers) > len(defenders):
            return PIECE_NAME[board_after.piece_type_at(sq)]
        # equal counts but a cheaper attacker: winning exchange/piece
        if attackers and cheapest_att < piece_value:
            return PIECE_NAME[board_after.piece_type_at(sq)]
    return None


def _piece_on_square_of_line(
    board: chess.Board, pv_uci: list[str], ply: int
) -> str | None:
    """Piece type captured at `ply` of the line (used to name missed wins)."""
    b = board.copy()
    for i, uci in enumerate(list(pv_uci)[: PV_WALK_PLIES]):
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            return None
        if move not in b.legal_moves:
            return None
        if i == ply:
            captured = _captured_piece(b, move)
            return PIECE_NAME[captured.piece_type] if captured else None
        b.push(move)
    return None
