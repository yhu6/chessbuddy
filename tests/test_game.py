"""GameService scenarios through the full stack (MockFish via real UCI)."""
import asyncio
import time

import chess
import pytest

from backend.game import GameError
from backend.pgn import build_pgn

from conftest import make_service


def test_fools_mate_hotseat(tmp_path):
    async def scenario():
        svc, store, engines, _ = make_service(tmp_path / "a.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="hotseat")
            gid, token = game["id"], game["token_white"]
            for uci in ("f2f3", "e7e5", "g2g4", "d8h4"):
                res = await svc.apply_move(gid, token, uci=uci)
            assert res["type"] == "game_over" and res["result"] == "0-1"
            st = svc.state(gid)
            assert st["game"]["status"] == "finished"
            assert st["game"]["reason"] == "checkmate"
            assert st["game"]["termination"] == "normal"
            assert st["legal"] == []  # no legal moves shown after game over
            text = build_pgn(store.get_game(gid), store.moves(gid))
            assert "1. f3 e5 2. g4 Qh4#" in text
            assert '[Result "0-1"]' in text
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_engine_game_white_replies_and_takeback(tmp_path):
    async def scenario():
        svc, store, engines, _ = make_service(tmp_path / "b.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="engine", human_color="white", level=5)
            gid, token = game["id"], game["token_white"]
            assert svc.state(gid)["turn"] == "white"
            res = await svc.apply_move(gid, token, uci="e2e4")
            assert res["type"] == "move" and res["san"] == "e4"
            await svc.wait_pending()  # engine's reply
            moves = store.moves(gid)
            assert len(moves) == 2
            assert svc.state(gid)["turn"] == "white"
            # takeback: undo pair -> back to start, human to move
            res = await svc.takeback(gid, token)
            assert res["type"] == "takeback"
            assert len(store.moves(gid)) == 0
            assert store.get_game(gid)["takebacks"] == 1
            assert svc.state(gid)["turn"] == "white"
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_engine_game_as_black_engine_opens(tmp_path):
    async def scenario():
        svc, store, engines, _ = make_service(tmp_path / "c.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="engine", human_color="black", level=3)
            gid, token = game["id"], game["token_black"]
            await svc.wait_pending()
            assert len(store.moves(gid)) == 1
            assert svc.state(gid)["turn"] == "black"
            res = await svc.apply_move(gid, token, uci="e7e5")
            assert res["san"] == "e5"
            await svc.wait_pending()
            assert len(store.moves(gid)) == 3
            # takeback keeps engine's opening move, undoes human+engine pair
            await svc.takeback(gid, token)
            assert len(store.moves(gid)) == 1
            assert svc.state(gid)["turn"] == "black"
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_cannot_move_while_engine_thinks(tmp_path):
    async def scenario():
        svc, store, engines, _ = make_service(tmp_path / "c2.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="engine", human_color="white", level=10)
            gid, token = game["id"], game["token_white"]
            await svc.apply_move(gid, token, uci="e2e4")
            # immediately try to move again while the engine computes
            with pytest.raises(GameError, match="engine's turn"):
                await svc.apply_move(gid, token, uci="g1f3")
            # let the engine task actually start thinking
            for _ in range(400):
                if gid in svc._thinking:
                    break
                await asyncio.sleep(0.005)
            assert gid in svc._thinking
            # and takeback is refused while the engine thinks
            with pytest.raises(GameError, match="thinking"):
                await svc.takeback(gid, token)
            await svc.wait_pending()
            assert len(store.moves(gid)) == 2
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_hint_marks_next_move(tmp_path):
    async def scenario():
        svc, store, engines, _ = make_service(tmp_path / "d.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="engine", human_color="white", level=10)
            gid, token = game["id"], game["token_white"]
            hint = await svc.hint(gid, token)
            assert hint["uci"] and hint["san"]
            board = chess.Board()
            assert board.parse_uci(hint["uci"]) in board.legal_moves
            await svc.apply_move(gid, token, uci=hint["uci"])
            assert store.moves(gid)[0]["hint_used"] == 1
            text = build_pgn(store.get_game(gid), store.moves(gid))
            assert "[%hint" in text
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_online_seat_tokens(tmp_path):
    async def scenario():
        svc, _, engines, _ = make_service(tmp_path / "e.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="online")
            gid = game["id"]
            # black token cannot move for white
            with pytest.raises(GameError, match="not your seat"):
                await svc.apply_move(gid, game["token_black"], uci="e2e4")
            await svc.apply_move(gid, game["token_white"], uci="e2e4")
            with pytest.raises(GameError, match="not your seat"):
                await svc.apply_move(gid, game["token_white"], uci="e7e5")
            await svc.apply_move(gid, game["token_black"], uci="e7e5")
            # hints disabled by default in online games
            with pytest.raises(GameError, match="disabled"):
                await svc.hint(gid, game["token_white"])
            # takeback is not available online
            with pytest.raises(GameError, match="not available"):
                await svc.takeback(gid, game["token_white"])
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_online_assist_allows_hints(tmp_path):
    async def scenario():
        svc, _, engines, _ = make_service(tmp_path / "f.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="online", assist=True)
            hint = await svc.hint(game["id"], game["token_white"])
            assert hint["san"]
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_clock_increment_and_settle(tmp_path):
    async def scenario():
        svc, _, engines, _ = make_service(tmp_path / "g.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="hotseat", tc={"base_s": 60, "inc_s": 5})
            gid, token = game["id"], game["token_white"]
            await svc.apply_move(gid, token, uci="e2e4")
            st = svc.state(gid)
            assert st["moves"][0]["clk_ms"] is not None
            # ~60s + 5s increment minus a few ms of elapsed
            assert 60_300 <= st["moves"][0]["clk_ms"] <= 65_100
            assert st["game"]["black_ms"] == 60_000
            # pause settles the running clock
            game = svc.store.get_game(gid)
            svc.store.update_game(gid, turn_started_ms=int(time.time() * 1000) - 4_000)
            await svc.pause(gid, game["token_black"])
            st = svc.state(gid)
            assert st["game"]["paused"] == 1
            assert st["game"]["turn_started_ms"] is None
            assert 55_000 <= st["game"]["black_ms"] <= 60_100  # 60s - ~4s elapsed
            # moves are rejected while paused
            with pytest.raises(GameError, match="paused"):
                await svc.apply_move(gid, game["token_white"], uci="e7e5")
            # resume restarts the timer
            await svc.pause(gid, game["token_white"], resume=True)
            st = svc.state(gid)
            assert st["game"]["paused"] == 0
            assert st["game"]["turn_started_ms"] is not None
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_sweeper_flags_timeout(tmp_path):
    async def scenario():
        svc, _, engines, _ = make_service(tmp_path / "h.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="hotseat", tc={"base_s": 60, "inc_s": 0})
            gid = game["id"]
            # force white into a lost-on-time state
            svc.store.update_game(
                gid,
                white_ms=1_000,
                turn_started_ms=int(time.time() * 1000) - 5_000,
            )
            flagged = await svc.sweep_clocks()
            assert gid in flagged
            st = svc.state(gid)
            assert st["game"]["status"] == "finished"
            assert st["game"]["result"] == "0-1"
            assert st["game"]["termination"] == "time forfeit"
            # idempotent: second sweep does nothing
            assert gid not in await svc.sweep_clocks()
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_timeout_vs_insufficient_material_is_draw(tmp_path):
    async def scenario():
        svc, _, engines, _ = make_service(tmp_path / "i.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="hotseat", tc={"base_s": 60, "inc_s": 0})
            gid = game["id"]
            # bare kings: opponent cannot mate -> draw on timeout
            board = chess.Board("k7/8/8/8/8/8/8/K7 w - - 0 1")
            res = await svc._timeout(svc.store.get_game(gid), board, "white")
            assert res["result"] == "1/2-1/2"
            assert svc.state(gid)["game"]["reason"] == "timeout vs insufficient material"
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_resign(tmp_path):
    async def scenario():
        svc, _, engines, _ = make_service(tmp_path / "j.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="hotseat")
            res = await svc.resign(game["id"], game["token_black"], "black")
            assert res["type"] == "game_over" and res["result"] == "1-0"
            assert svc.state(game["id"])["game"]["termination"] == "resignation"
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_moves_after_game_over_rejected(tmp_path):
    async def scenario():
        svc, _, engines, _ = make_service(tmp_path / "k.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="hotseat")
            gid, token = game["id"], game["token_white"]
            for uci in ("f2f3", "e7e5", "g2g4", "d8h4"):
                await svc.apply_move(gid, token, uci=uci)
            with pytest.raises(GameError, match="over"):
                await svc.apply_move(gid, token, uci="a2a3")
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_analysis_flow(tmp_path):
    async def scenario():
        svc, store, engines, runner = make_service(tmp_path / "l.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="hotseat")
            gid, token = game["id"], game["token_white"]
            for uci in ("e2e4", "e7e5"):
                await svc.apply_move(gid, token, uci=uci)
            await svc.resign(gid, token, "white")
            # analysis only after game over
            assert runner.start(gid)["status"] == "running"
            for _ in range(100):
                if store.get_game(gid)["analysis_status"] != "running":
                    break
                await asyncio.sleep(0.05)
            g = store.get_game(gid)
            assert g["analysis_status"] == "done"
            assert g["analysis_progress"] == 1.0
            assert g["start_eval_cp"] is not None
            moves = store.moves(gid)
            assert all(m["eval_cp"] is not None for m in moves)
            assert moves[0]["best_move"] is not None  # alternative to e4
            assert all(
                m["quality"] in ("best", "good", "inaccuracy", "mistake", "blunder")
                for m in moves
            )
            text = build_pgn(g, moves)
            assert "[%eval" in text
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_analysis_only_when_finished(tmp_path):
    async def scenario():
        svc, _, engines, runner = make_service(tmp_path / "m.db")
        await engines.start()
        try:
            game = await svc.new_game(mode="hotseat")
            with pytest.raises(GameError, match="after the game"):
                runner.start(game["id"])
        finally:
            await engines.stop()

    asyncio.run(scenario())


def test_validation_errors(tmp_path):
    async def scenario():
        svc, _, engines, _ = make_service(tmp_path / "n.db")
        await engines.start()
        try:
            with pytest.raises(GameError, match="mode"):
                await svc.new_game(mode="pvp")
            with pytest.raises(GameError, match="level"):
                await svc.new_game(mode="engine", level=11)
            with pytest.raises(GameError, match="base"):
                await svc.new_game(mode="hotseat", tc={"base_s": 5})
            game = await svc.new_game(mode="hotseat")
            gid, token = game["id"], game["token_white"]
            with pytest.raises(GameError, match="illegal"):
                await svc.apply_move(gid, token, uci="e2e5")
            with pytest.raises(GameError, match="token"):
                await svc.apply_move(gid, "bogus", uci="e2e4")
            with pytest.raises(GameError, match="not found"):
                svc.state("nope")
        finally:
            await engines.stop()

    asyncio.run(scenario())
