"""API-level tests via FastAPI TestClient (lifespan + MockFish)."""
import time

import pytest
from fastapi.testclient import TestClient

from backend.main import build_app

from conftest import MOCK_CMD


@pytest.fixture()
def client(tmp_path):
    app = build_app(db_path=tmp_path / "api.db", engine_command=MOCK_CMD)
    with TestClient(app) as c:
        yield c


def test_health(client):
    h = client.get("/api/health").json()
    assert h["mock"] is True
    assert h["engine"].startswith("MockFish")
    assert h["elo_min"] == 1320 and h["elo_max"] == 3190


def test_create_and_play_engine_game(client):
    r = client.post("/api/games", json={
        "mode": "engine", "human_color": "white", "level": 4,
    })
    assert r.status_code == 200
    body = r.json()
    gid = body["game_id"]
    token = body["tokens"]["white"]
    st = body["state"]
    assert st["turn"] == "white"
    assert st["level_label"]
    assert len(st["legal"]) == 20

    r = client.post(f"/api/games/{gid}/move", json={"token": token, "uci": "e2e4"})
    assert r.status_code == 200
    assert r.json()["san"] == "e4"

    # wait for engine reply via polling
    for _ in range(100):
        st = client.get(f"/api/games/{gid}").json()
        if len(st["moves"]) >= 2:
            break
        time.sleep(0.05)
    assert len(st["moves"]) == 2
    assert st["turn"] == "white"


def test_illegal_and_offturn_moves(client):
    r = client.post("/api/games", json={"mode": "hotseat"})
    body = r.json()
    gid, token = body["game_id"], body["tokens"]["white"]
    r = client.post(f"/api/games/{gid}/move", json={"token": token, "uci": "e2e5"})
    assert r.status_code == 409
    # engine mode: cannot move for the engine
    r = client.post("/api/games", json={"mode": "engine", "level": 1})
    body = r.json()
    gid, token = body["game_id"], body["tokens"]["black"]
    r = client.post(f"/api/games/{gid}/move", json={"token": token, "uci": "e7e5"})
    assert r.status_code == 409


def test_hint_endpoint(client):
    r = client.post("/api/games", json={"mode": "engine", "level": 5})
    body = r.json()
    gid, token = body["game_id"], body["tokens"]["white"]
    r = client.post(f"/api/games/{gid}/hint", json={"token": token})
    assert r.status_code == 200
    hint = r.json()
    assert hint["san"] and hint["uci"]
    assert hint["engine"].startswith("MockFish")
    # move the hinted move -> flagged in PGN
    r = client.post(f"/api/games/{gid}/move", json={"token": token, "uci": hint["uci"]})
    assert r.status_code == 200
    pgn = client.get(f"/api/games/{gid}/pgn").text
    assert "[%hint" in pgn


def test_pgn_export_headers(client):
    r = client.post("/api/games", json={"mode": "engine", "level": 3, "tc": {"base_s": 300, "inc_s": 5}})
    gid = r.json()["game_id"]
    token = r.json()["tokens"]["white"]
    client.post(f"/api/games/{gid}/move", json={"token": token, "uci": "e2e4"})
    r = client.get(f"/api/games/{gid}/pgn")
    assert r.status_code == 200
    assert 'Content-Disposition' in r.headers
    text = r.text
    assert '[TimeControl "300+5"]' in text
    assert '[Mode "human-vs-engine"]' in text
    assert "[EngineLevel \"3\"]" in text
    assert "1. e4" in text
    assert "[%clk" in text


def test_pgn_import(client):
    text = '[Event "Imported"]\n[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n1. d4 d5 2. c4 e6 1-0\n'
    r = client.post("/api/replays/import", json={"pgn": text})
    assert r.status_code == 200
    gid = r.json()["game_id"]
    st = client.get(f"/api/games/{gid}").json()
    assert st["game"]["mode"] == "replay"
    assert st["game"]["status"] == "finished"
    assert len(st["moves"]) == 4
    # bad PGN rejected
    r = client.post("/api/replays/import", json={"pgn": "1. e4 e5 2. Nf6 *"})
    assert r.status_code == 422


def test_takeback_endpoint(client):
    r = client.post("/api/games", json={"mode": "hotseat"})
    body = r.json()
    gid, token = body["game_id"], body["tokens"]["white"]
    client.post(f"/api/games/{gid}/move", json={"token": token, "uci": "e2e4"})
    r = client.post(f"/api/games/{gid}/takeback", json={"token": token})
    assert r.status_code == 200
    st = client.get(f"/api/games/{gid}").json()
    assert len(st["moves"]) == 0


def test_pause_endpoint(client):
    r = client.post("/api/games", json={"mode": "hotseat", "tc": {"base_s": 300}})
    body = r.json()
    gid, token = body["game_id"], body["tokens"]["white"]
    r = client.post(f"/api/games/{gid}/pause", json={"token": token})
    assert r.status_code == 200
    st = client.get(f"/api/games/{gid}").json()
    assert st["game"]["paused"] == 1
    r = client.post(f"/api/games/{gid}/pause", json={"token": token, "resume": True})
    assert r.status_code == 200
    st = client.get(f"/api/games/{gid}").json()
    assert st["game"]["paused"] == 0


def test_online_pause_requires_consent(client):
    r = client.post("/api/games", json={"mode": "online", "tc": {"base_s": 300}})
    body = r.json()
    gid = body["game_id"]
    tw, tb = body["tokens"]["white"], body["tokens"]["black"]
    # white requests; still not paused
    client.post(f"/api/games/{gid}/pause", json={"token": tw})
    st = client.get(f"/api/games/{gid}").json()
    assert st["game"]["paused"] == 0
    assert st["game"]["pause_requested_by"] == "white"
    # white asking again cancels
    client.post(f"/api/games/{gid}/pause", json={"token": tw})
    assert client.get(f"/api/games/{gid}").json()["game"]["pause_requested_by"] is None
    # white requests, black accepts -> paused
    client.post(f"/api/games/{gid}/pause", json={"token": tw})
    client.post(f"/api/games/{gid}/pause", json={"token": tb})
    st = client.get(f"/api/games/{gid}").json()
    assert st["game"]["paused"] == 1
    # either seat resumes
    client.post(f"/api/games/{gid}/pause", json={"token": tb, "resume": True})
    assert client.get(f"/api/games/{gid}").json()["game"]["paused"] == 0


def test_sweeper_via_lifespan(client):
    r = client.post("/api/games", json={"mode": "hotseat", "tc": {"base_s": 60}})
    body = r.json()
    gid = body["game_id"]
    # force an expired clock directly through the app's store
    app_store = client.app.state.store
    app_store.update_game(
        gid, white_ms=1, turn_started_ms=int(time.time() * 1000) - 5_000
    )
    for _ in range(60):
        st = client.get(f"/api/games/{gid}").json()
        if st["game"]["status"] == "finished":
            break
        time.sleep(0.1)
    assert st["game"]["status"] == "finished"
    assert st["game"]["termination"] == "time forfeit"
    assert st["game"]["result"] == "0-1"


def test_websocket_flow(client):
    r = client.post("/api/games", json={"mode": "hotseat"})
    body = r.json()
    gid, token = body["game_id"], body["tokens"]["white"]
    with client.websocket_connect(f"/ws/{gid}?t={token}") as ws:
        hello = ws.receive_json()
        assert hello == {"type": "hello", "role": "white"}
        client.post(f"/api/games/{gid}/move", json={"token": token, "uci": "e2e4"})
        evt = ws.receive_json()
        assert evt["type"] == "state" and evt["reason"] == "move"
        assert evt["san"] == "e4"
        assert evt["state"]["moves"][0]["san"] == "e4"


def test_analyze_endpoint(client):
    r = client.post("/api/games", json={"mode": "hotseat"})
    body = r.json()
    gid, token = body["game_id"], body["tokens"]["white"]
    for uci in ("f2f3", "e7e5", "g2g4", "d8h4"):
        client.post(f"/api/games/{gid}/move", json={"token": token, "uci": uci})
    r = client.post(f"/api/games/{gid}/analyze")
    assert r.status_code == 200
    for _ in range(200):
        st = client.get(f"/api/games/{gid}").json()
        if st["game"]["analysis_status"] != "running":
            break
        time.sleep(0.05)
    assert st["game"]["analysis_status"] == "done"
    assert all(m["eval_cp"] is not None for m in st["moves"])

    # quality + explanation are serialized per move (regression guard: the
    # replay view reads these directly — dropping one breaks the why panel)
    keys = ("quality", "loss_cp", "best_san", "best_line_san",
            "refut_uci", "refut_san", "refut_line_san", "why")
    assert all(all(k in m for k in keys) for m in st["moves"])
    assert all(m["quality"] in ("best", "good", "inaccuracy", "mistake", "blunder")
               for m in st["moves"])

    # 2. g4?? walks into fool's mate: blunder, refutation Qh4#
    g4 = st["moves"][2]
    assert g4["san"] == "g4"
    assert g4["quality"] == "blunder"
    assert "mate" in (g4["why"] or "")
    assert g4["refut_uci"] == "d8h4"
    assert g4["refut_san"] == "Qh4#"
    assert g4["loss_cp"] >= 250

    # the mating move itself was the engine's top choice
    assert st["moves"][3]["quality"] == "best"

    # annotations are baked into the PGN: $4 NAG + the why sentence
    pgn = client.get(f"/api/games/{gid}/pgn").text
    assert "g4 $4" in pgn
    assert g4["why"] in pgn
    assert "[%eval" in pgn


def test_app_code_sent_no_cache(client):
    # regression: browsers heuristically cached js/index.html across deploys,
    # so a server update left users on the old SPA code (missing UI features)
    r = client.get("/js/replay.js")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    r = client.get("/")
    assert r.headers["cache-control"] == "no-cache"
    # vendored libs are pinned — heuristic caching is fine there
    r = client.get("/vendor/cm-chessboard/src/Chessboard.js")
    assert "cache-control" not in r.headers


def test_state_moves_include_fen_after(client):
    # regression: the replay view steps the board via moves[i]["fen_after"];
    # it was missing from the serialized state, so the board stayed on the
    # start position during step-by-step replay.
    r = client.post("/api/games", json={"mode": "hotseat"})
    body = r.json()
    gid, token = body["game_id"], body["tokens"]["white"]
    client.post(f"/api/games/{gid}/move", json={"token": token, "uci": "e2e4"})
    st = client.get(f"/api/games/{gid}").json()
    assert st["moves"][0]["fen_after"].startswith(
        "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR"
    )


def test_games_list(client):
    client.post("/api/games", json={"mode": "hotseat"})
    client.post("/api/games", json={"mode": "engine", "level": 2})
    r = client.get("/api/games").json()
    assert len(r["games"]) == 2
    assert "token_white" not in r["games"][0]
