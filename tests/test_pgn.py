import pytest

from backend.pgn import fmt_clk, fmt_eval, import_pgn


def test_fmt_clk():
    assert fmt_clk(0) == "0:00:00.00"
    assert fmt_clk(299_712) == "0:04:59.71"
    assert fmt_clk(3_600_000) == "1:00:00.00"
    assert fmt_clk(-5) == "0:00:00.00"


def test_fmt_eval():
    assert fmt_eval(34, None) == "+0.34"
    assert fmt_eval(-120, None) == "-1.20"
    assert fmt_eval(None, 3) == "#3"
    assert fmt_eval(None, 0) == "#0"


def test_import_roundtrip():
    text = """[Event "Test"]
[White "Alice"]
[Black "Bob"]
[Result "1-0"]

1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 1-0
"""
    headers, moves = import_pgn(text)
    assert headers["White"] == "Alice"
    assert headers["Result"] == "1-0"
    assert [m["san"] for m in moves] == ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6"]
    assert moves[0]["uci"] == "e2e4"
    assert moves[3]["fen_after"].startswith("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2")


def test_import_rejects_illegal():
    with pytest.raises(ValueError, match="illegal"):
        import_pgn('[Result "*"]\n\n1. e4 e5 2. Nf6 *\n')


def test_import_rejects_empty():
    with pytest.raises(ValueError):
        import_pgn('[Event "x"]\n\n*\n')


def test_import_accepts_clock_comments():
    text = '[Result "*"]\n\n1. e4 {[%clk 0:04:59]} e5 {[%clk 0:04:58]} *\n'
    _, moves = import_pgn(text)
    assert len(moves) == 2
