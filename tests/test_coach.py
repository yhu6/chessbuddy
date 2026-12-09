"""Unit tests for backend/coach.py — classification and explanations.

Everything here is synthetic engine info on crafted positions: no engine
needed, fully deterministic.
"""
from __future__ import annotations

import chess
import pytest

from backend import coach


def info(cp=None, mate=None, best=None, pv=()):
    return {"cp": cp, "mate": mate, "best": best, "pv_uci": list(pv)}


def move(board, uci):
    return chess.Move.from_uci(uci)


# ---------------------------------------------------------------- classify
@pytest.mark.parametrize(
    "before_cp,after_cp,expected",
    [
        (30, 10, "good"),        # loss 20
        (30, -20, "inaccuracy"),  # loss 50
        (30, -70, "mistake"),     # loss 100
        (30, -220, "blunder"),    # loss 250
        (None, 0, None),
        (0, None, None),
    ],
)
def test_classify_thresholds(before_cp, after_cp, expected):
    b = chess.Board()
    played = move(b, "e2e4")
    b_after = chess.Board()
    b_after.push_uci("e2e4")
    quality, loss = coach.classify(b, played, info(cp=before_cp), info(cp=after_cp))
    assert quality == expected
    if expected is None:
        assert loss is None
    else:
        expected_loss = max((before_cp or 0) - (after_cp or 0), 0)
        assert loss == expected_loss


def test_classify_best_move():
    b = chess.Board()
    played = move(b, "e2e4")
    quality, _ = coach.classify(
        b, played, info(cp=20, best="e2e4"), info(cp=5)
    )
    assert quality == "best"


def test_classify_black_mover_pov():
    # black to move; white-POV evals: -100 (black up a pawn) -> +50 (black worse)
    b = chess.Board()
    b.push_uci("e2e4")
    played = move(b, "g8f6")
    b_after = b.copy()
    b_after.push_uci("g8f6")
    # mover is black: mover POV before +100, after -50 => loss 150
    quality, loss = coach.classify(b, played, info(cp=-100), info(cp=50))
    assert quality == "mistake"
    assert loss == 150


# -------------------------------------------------------------- explanations
def test_explain_allows_mate():
    # fool's mate: 1. f3 e5 2. g4?? — black mates with Qh4#
    before = chess.Board()
    for uci in ("f2f3", "e7e5"):
        before.push_uci(uci)
    played = move(before, "g2g4")
    after = before.copy()
    after.push_uci("g2g4")

    note = coach.explain_move(
        before, played, after,
        info(cp=0, best="e2e4", pv=["e2e4", "e7e5", "g1f3"]),
        info(cp=-99_999, mate=-1, best="d8h4", pv=["d8h4"]),
    )
    assert note["quality"] == "blunder"
    assert note["loss_cp"] >= 99_000
    assert "mate in 1" in note["why"]
    assert "Qh4" in note["why"]
    assert note["refut_uci"] == "d8h4"
    assert note["refut_san"] == "Qh4#"
    assert note["best_san"] == "e4"


def test_explain_missed_mate():
    # mover (white) had mate in 2, played something else
    before = chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    # a back-rank mate setup: Ra8+ would be there in a real position; here we
    # only need the engine verdicts
    played = move(before, "h2h3")
    after = before.copy()
    after.push_uci("h2h3")

    note = coach.explain_move(
        before, played, after,
        info(cp=99_998, mate=2, best="a1a8", pv=["a1a8", "g8h7", "a8a7"]),
        info(cp=100),
    )
    assert note["quality"] == "blunder"
    assert "mate in 2" in note["why"]
    assert "throws it away" in note["why"]


def test_explain_hangs_piece():
    # white knight on e4 is attacked by the d5 pawn; white ignores it
    before = chess.Board("4k3/8/8/3p4/4N3/8/P7/4K3 w - - 0 1")
    played = move(before, "a2a3")
    after = before.copy()
    after.push_uci("a2a3")

    note = coach.explain_move(
        before, played, after,
        info(cp=300, best="e4g3", pv=["e4g3", "e8d7", "h2h4"]),
        info(cp=100, best="d5e4", pv=["d5e4"]),
    )
    assert note["quality"] == "mistake"
    assert "knight on e4" in note["why"]
    assert "dxe4" in note["why"]
    assert note["refut_san"] == "dxe4"


def test_explain_missed_material_win():
    # black queen hangs on e5 (Rh5 attacks it); white retreats the rook
    # instead of taking. Engine verdicts: before = +5.0, after = -4.0.
    before = chess.Board("4k3/8/8/4q2R/8/8/8/6K1 w - - 0 1")
    played = move(before, "h5h3")
    after = before.copy()
    after.push_uci("h5h3")

    note = coach.explain_move(
        before, played, after,
        info(cp=500, best="h5e5", pv=["h5e5", "e8d7", "a1a2"]),
        info(cp=-400, best="e5c3", pv=["e5c3", "h3h5", "e5e7"]),
    )
    assert note["quality"] == "blunder"
    assert "queen on e5" in note["why"]
    assert "Rxe5" in note["why"]
    assert note["best_san"] == "Rxe5+"  # the capture happens to give check


def test_explain_eval_swing_fallback():
    # no mate, no material swing on either line -> plain eval drop
    before = chess.Board()
    played = move(before, "g1f3")
    after = before.copy()
    after.push_uci("g1f3")

    note = coach.explain_move(
        before, played, after,
        info(cp=120, best="e2e4", pv=["e2e4", "e7e5"]),
        info(cp=-30, best="e7e5", pv=["e7e5", "g1f3"]),
    )
    assert note["quality"] == "mistake"  # 150cp loss
    assert "drops the evaluation" in note["why"]
    assert "Better was e4" in note["why"]
    assert note["loss_cp"] == 150


def test_explain_best_and_good_have_no_refutation_panel_data():
    before = chess.Board()
    played = move(before, "e2e4")
    after = before.copy()
    after.push_uci("e2e4")

    note = coach.explain_move(
        before, played, after,
        info(cp=20, best="e2e4", pv=["e2e4", "e7e5", "g1f3"]),
        info(cp=20, best="e7e5", pv=["e7e5"]),
    )
    assert note["quality"] == "best"
    assert note["why"] == "The engine's top choice."
    assert note["best_line_san"] == "e4 e5 Nf3"

    note = coach.explain_move(
        before, move(before, "g1f3"), after,
        info(cp=20, best="e2e4", pv=["e2e4"]),
        info(cp=10, best="e7e5", pv=["e7e5"]),
    )
    assert note["quality"] == "good"
    assert note["why"] is None


def test_line_san_tolerates_garbage():
    b = chess.Board()
    assert coach._line_san(b, ["e2e4", "zz", "e7e5"]) == "e4"
    assert coach._line_san(b, []) == ""


# ----------------------------------------------------------------- store
def test_store_migrates_old_moves_table(tmp_path):
    import sqlite3

    from backend.store import Store

    p = tmp_path / "old.db"
    conn = sqlite3.connect(str(p))
    conn.executescript(
        """
        CREATE TABLE games(id TEXT PRIMARY KEY, status TEXT, updated_ms INTEGER, created_ms INTEGER);
        CREATE TABLE moves(
          game_id TEXT NOT NULL, ply INTEGER NOT NULL, uci TEXT NOT NULL,
          san TEXT NOT NULL, fen_after TEXT NOT NULL, clk_ms INTEGER,
          eval_cp INTEGER, eval_mate INTEGER, best_move TEXT,
          hint_used INTEGER DEFAULT 0, took_ms INTEGER,
          PRIMARY KEY(game_id, ply)
        );
        INSERT INTO moves VALUES('g1', 1, 'e2e4', 'e4', 'x', NULL, NULL, NULL, NULL, 0, NULL);
        """
    )
    conn.commit()
    conn.close()

    s = Store(p)  # migration must add the new columns
    s.set_move_fields("g1", 1, quality="blunder", why="test")
    m = s.moves("g1")[0]
    assert m["quality"] == "blunder"
    assert m["why"] == "test"
    assert m["san"] == "e4"  # old data preserved
    s.close()
