"""FastAPI app assembly: routes, WebSocket endpoint, static frontend,
lifespan (engine startup, clock sweeper) (DESIGN.md §3)."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from . import config
from .analysis import AnalysisRunner
from .api import router as api_router
from .engine import EngineManager
from .game import GameError, GameService
from .store import Store
from .ws import Hub

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("chessbuddy")

# App code (index.html, js/, css/) changes between deploys; browsers must
# revalidate it instead of serving stale ES modules from heuristic cache.
# `no-cache` + ETag still gives cheap 304s; vendor/ stays heuristic (pinned).
_NO_CACHE_PREFIXES = ("/js/", "/css/")


async def _revalidate_app_code(request: Request, call_next) -> Response:
    response = await call_next(request)
    path = request.url.path
    if path in ("/", "/index.html") or path.startswith(_NO_CACHE_PREFIXES):
        response.headers["Cache-Control"] = "no-cache"
    return response


def build_app(db_path=None, engine_command=None, pool_size=None) -> FastAPI:
    store = Store(db_path or config.DB_PATH)
    engines = EngineManager(engine_command, pool_size=pool_size)
    hub = Hub()
    service = GameService(store, engines, hub)
    analysis = AnalysisRunner(store, engines)

    sweeper_task: asyncio.Task | None = None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal sweeper_task
        await engines.start()

        async def sweep_loop():
            while True:
                await asyncio.sleep(1.0)
                try:
                    await service.sweep_clocks()
                except Exception:  # pragma: no cover
                    log.exception("clock sweeper error")

        sweeper_task = asyncio.get_running_loop().create_task(sweep_loop())
        log.info(
            "ChessBuddy ready: engine=%s db=%s (mock=%s)",
            engines.id_name, store and "ok", engines.is_mock,
        )
        try:
            yield
        finally:
            if sweeper_task:
                sweeper_task.cancel()
            await engines.stop()
            store.close()

    app = FastAPI(title="ChessBuddy", lifespan=lifespan)
    app.middleware("http")(_revalidate_app_code)
    app.state.store = store
    app.state.engines = engines
    app.state.service = service
    app.state.analysis = analysis
    app.state.hub = hub
    app.include_router(api_router)

    @app.websocket("/ws/{game_id}")
    async def ws_endpoint(ws: WebSocket, game_id: str):
        token = ws.query_params.get("t")
        game = store.get_game(game_id)
        if game is None:
            await ws.close(code=4404)
            return
        await hub.connect(ws, game_id)
        role = "spectator"
        if token == game["token_white"]:
            role = "white"
        elif token == game["token_black"]:
            role = "black"
        try:
            await ws.send_json({"type": "hello", "role": role})
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        finally:
            hub.disconnect(ws, game_id)

    # Static frontend last (html=True serves index.html at "/").
    app.mount("/", StaticFiles(directory=str(config.WEB_DIR), html=True), name="web")
    return app


app = build_app()
