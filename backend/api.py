"""REST API surface (DESIGN.md §10). Thin: validation in pydantic,
all logic in GameService."""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import pgn as pgn_mod
from .game import GameError
from .store import Store

router = APIRouter(prefix="/api")


class TcIn(BaseModel):
    base_s: int = Field(ge=15, le=10800)
    inc_s: int = Field(ge=0, le=60, default=0)


class NewGameIn(BaseModel):
    mode: str
    human_color: str = "white"
    level: int | None = Field(default=None, ge=1, le=10)
    tc: TcIn | None = None
    assist: bool = False
    white_name: str | None = None
    black_name: str | None = None


class MoveIn(BaseModel):
    token: str
    uci: str | None = None
    san: str | None = None


class TokenIn(BaseModel):
    token: str | None = None


class ResignIn(BaseModel):
    token: str | None = None
    color: str


class PauseIn(BaseModel):
    token: str | None = None
    resume: bool = False


class PgnIn(BaseModel):
    pgn: str


def _svc(request: Request):
    return request.app.state.service


def _store(request: Request) -> Store:
    return request.app.state.store


def _engines(request: Request):
    return request.app.state.engines


def _analysis(request: Request):
    return request.app.state.analysis


@router.post("/games")
async def create_game(body: NewGameIn, request: Request):
    game = await _svc(request).new_game(
        mode=body.mode,
        human_color=body.human_color,
        level=body.level,
        tc=None if body.tc is None else body.tc.model_dump(),
        assist=body.assist,
        white_name=body.white_name,
        black_name=body.black_name,
    )
    state = _svc(request).state(game["id"])
    resp = {
        "game_id": game["id"],
        "tokens": {"white": game["token_white"], "black": game["token_black"]},
        "state": state,
    }
    if game["mode"] == "online":
        # join link carries the seat OPPOSITE the creator's chosen side
        creator_color = game["human_color"] or body.human_color
        other = "black" if creator_color == "white" else "white"
        resp["join_url"] = f"/#/play/{game['id']}?t={game['token_' + other]}"
    return resp


@router.get("/games")
async def list_games(request: Request, status: str | None = None, limit: int = 100):
    games = _store(request).list_games(status=status, limit=limit)
    return {"games": games}


@router.get("/games/{game_id}")
async def get_game(game_id: str, request: Request):
    try:
        return _svc(request).state(game_id)
    except GameError as exc:
        raise _http(exc) from None


@router.post("/games/{game_id}/move")
async def make_move(game_id: str, body: MoveIn, request: Request):
    try:
        return await _svc(request).apply_move(
            game_id, body.token, uci=body.uci, san=body.san
        )
    except GameError as exc:
        raise _http(exc) from None


@router.post("/games/{game_id}/hint")
async def get_hint(game_id: str, body: TokenIn, request: Request):
    try:
        return await _svc(request).hint(game_id, body.token)
    except GameError as exc:
        raise _http(exc) from None


@router.post("/games/{game_id}/takeback")
async def take_back(game_id: str, body: TokenIn, request: Request):
    try:
        return await _svc(request).takeback(game_id, body.token)
    except GameError as exc:
        raise _http(exc) from None


@router.post("/games/{game_id}/resign")
async def resign(game_id: str, body: ResignIn, request: Request):
    try:
        return await _svc(request).resign(game_id, body.token, body.color)
    except GameError as exc:
        raise _http(exc) from None


@router.post("/games/{game_id}/pause")
async def pause(game_id: str, body: PauseIn, request: Request):
    try:
        return await _svc(request).pause(game_id, body.token, resume=body.resume)
    except GameError as exc:
        raise _http(exc) from None


@router.post("/games/{game_id}/analyze")
async def analyze(game_id: str, request: Request):
    try:
        return _analysis(request).start(game_id)
    except GameError as exc:
        raise _http(exc) from None


@router.get("/games/{game_id}/pgn", response_class=PlainTextResponse)
async def export_pgn(game_id: str, request: Request):
    game = _store(request).get_game(game_id)
    if game is None:
        return PlainTextResponse("game not found", status_code=404)
    moves = _store(request).moves(game_id)
    text = pgn_mod.build_pgn(game, moves)
    return Response(
        content=text,
        media_type="application/x-chess-pgn",
        headers={"Content-Disposition": f'attachment; filename="chessbuddy-{game_id}.pgn"'},
    )


@router.post("/replays/import")
async def import_replay(body: PgnIn, request: Request):
    try:
        headers, moves = pgn_mod.import_pgn(body.pgn)
    except ValueError as exc:
        raise _http(GameError(str(exc), status=422)) from None
    store = _store(request)
    tc_base = tc_inc = None
    tc_raw = headers.get("TimeControl", "-")
    if tc_raw and tc_raw not in ("-", "?"):
        try:
            if "+" in tc_raw:
                b, i = tc_raw.split("+", 1)
                tc_base, tc_inc = int(b), int(i)
            else:
                tc_base, tc_inc = int(tc_raw), 0
        except ValueError:
            tc_base = tc_inc = None
    game_id = store.new_id()
    now_ms = int(time.time() * 1000)
    game = store.create_game(
        id=game_id,
        mode="replay",
        status="finished",
        result=headers.get("Result", "*") or "*",
        termination=headers.get("Termination") or "imported",
        white_name=headers.get("White", "White")[:60],
        black_name=headers.get("Black", "Black")[:60],
        tc_base_s=tc_base,
        tc_inc_s=tc_inc,
        token_white=store.new_token(),
        token_black=store.new_token(),
        created_ms=now_ms,
    )
    for m in moves:
        store.append_move(game_id, m["ply"], m["uci"], m["san"], m["fen_after"])
    return {"game_id": game_id}


@router.get("/health")
async def health(request: Request):
    h = _engines(request).health()
    h["games"] = len(_store(request).list_games(limit=1000))
    return h


def _http(exc: GameError):
    return HTTPException(status_code=exc.status, detail=str(exc))
