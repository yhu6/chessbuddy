"""WebSocket hub: per-game broadcast rooms (DESIGN.md D7).

WS is server->client push only; every payload is a self-contained state
snapshot, so a reconnecting client never needs to replay missed events —
it just re-attaches (and the payload embeds the reason for the update).
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("chessbuddy.ws")


class Hub:
    def __init__(self):
        self._rooms: dict[str, set[Any]] = {}

    async def connect(self, ws, game_id: str) -> None:
        await ws.accept()
        self._rooms.setdefault(game_id, set()).add(ws)

    def disconnect(self, ws, game_id: str) -> None:
        room = self._rooms.get(game_id)
        if room is None:
            return
        room.discard(ws)
        if not room:
            self._rooms.pop(game_id, None)

    def connections(self, game_id: str) -> int:
        return len(self._rooms.get(game_id, ()))

    async def broadcast(self, game_id: str, payload: dict) -> None:
        room = list(self._rooms.get(game_id, ()))
        dead = []
        for ws in room:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws, game_id)
