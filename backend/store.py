"""SQLite persistence — the ONLY module that touches SQL (DESIGN.md D8).

SQLite in WAL mode, one connection funneled through an RLock. Queries are
microseconds-to-milliseconds on a local file, so calling these synchronously
from async handlers is fine at our scale; the lock serializes writers.
"""
from __future__ import annotations

import secrets
import sqlite3
import string
import threading
import time
from pathlib import Path

ID_ALPHABET = string.ascii_lowercase + string.digits

SCHEMA = """
CREATE TABLE IF NOT EXISTS games(
  id TEXT PRIMARY KEY,
  mode TEXT NOT NULL,                -- engine | hotseat | online | replay
  status TEXT NOT NULL DEFAULT 'active',
  result TEXT,                       -- "1-0" | "0-1" | "1/2-1/2" | "*"
  termination TEXT,                  -- normal | time forfeit | resignation | abandoned
  reason TEXT,                       -- checkmate | stalemate | timeout | ...
  white_name TEXT DEFAULT 'White',
  black_name TEXT DEFAULT 'Black',
  human_color TEXT,                  -- engine mode: the human's color
  engine_level INTEGER,
  assist_allowed INTEGER DEFAULT 0,  -- online: hints allowed
  tc_base_s INTEGER,                 -- NULL => unlimited
  tc_inc_s INTEGER,
  white_ms INTEGER, black_ms INTEGER, turn_started_ms INTEGER,
  paused INTEGER DEFAULT 0, pause_requested_by TEXT,
  hint_ply INTEGER,                  -- ply that will be flagged hint_used
  takebacks INTEGER DEFAULT 0,
  token_white TEXT NOT NULL, token_black TEXT NOT NULL,
  analysis_status TEXT DEFAULT 'none',   -- none | running | done | failed
  analysis_progress REAL DEFAULT 0,
  start_eval_cp INTEGER, start_eval_mate INTEGER,
  created_ms INTEGER, updated_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_games_status ON games(status, updated_ms);

CREATE TABLE IF NOT EXISTS moves(
  game_id TEXT NOT NULL,
  ply INTEGER NOT NULL,              -- 1-based
  uci TEXT NOT NULL,
  san TEXT NOT NULL,
  fen_after TEXT NOT NULL,
  clk_ms INTEGER,                    -- mover's remaining clock after this move
  eval_cp INTEGER,                   -- white-POV eval of position AFTER this ply
  eval_mate INTEGER,                 -- white-POV mate distance, if mate
  best_move TEXT,                    -- engine best alternative BEFORE this ply
  quality TEXT,                      -- best|good|inaccuracy|mistake|blunder
  loss_cp INTEGER,                   -- mover-POV centipawn loss of this move
  best_san TEXT,                     -- SAN of the engine's alternative
  best_line_san TEXT,                -- engine's preferred line, space-joined SAN
  refut_uci TEXT,                    -- first move of the punishment line
  refut_san TEXT,                    -- its SAN
  refut_line_san TEXT,               -- punishment line, space-joined SAN
  why TEXT,                          -- human explanation of the verdict
  hint_used INTEGER DEFAULT 0,
  took_ms INTEGER,
  PRIMARY KEY(game_id, ply)
);
CREATE INDEX IF NOT EXISTS idx_moves_game ON moves(game_id);
"""

# (column, declaration) pairs added to `moves` after the quality/explanation
# feature — old databases get them via ALTER TABLE at startup.
MOVES_MIGRATION_COLUMNS = (
    ("quality", "TEXT"),
    ("loss_cp", "INTEGER"),
    ("best_san", "TEXT"),
    ("best_line_san", "TEXT"),
    ("refut_uci", "TEXT"),
    ("refut_san", "TEXT"),
    ("refut_line_san", "TEXT"),
    ("why", "TEXT"),
)

GAME_PUBLIC_COLUMNS = (
    "id, mode, status, result, termination, reason, white_name, black_name,"
    " human_color, engine_level, assist_allowed, tc_base_s, tc_inc_s,"
    " white_ms, black_ms, turn_started_ms, paused, pause_requested_by,"
    " takebacks, analysis_status, analysis_progress, start_eval_cp,"
    " start_eval_mate, created_ms, updated_ms"
)


def _now_ms() -> int:
    return int(time.time() * 1000)


class Store:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        self._lock = threading.RLock()
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a database was first created."""
        with self._lock:
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(moves)")}
            for name, decl in MOVES_MIGRATION_COLUMNS:
                if name not in cols:
                    self._conn.execute(f"ALTER TABLE moves ADD COLUMN {name} {decl}")

    # ------------------------------------------------------------------ ids
    def new_id(self, k: int = 8) -> str:
        while True:
            candidate = "".join(secrets.choice(ID_ALPHABET) for _ in range(k))
            with self._lock:
                if not self._conn.execute(
                    "SELECT 1 FROM games WHERE id=?", (candidate,)
                ).fetchone():
                    return candidate

    @staticmethod
    def new_token() -> str:
        return secrets.token_hex(16)  # 128-bit capability token

    # --------------------------------------------------------------- games
    def create_game(self, **cols) -> dict:
        cols.setdefault("created_ms", _now_ms())
        cols["updated_ms"] = cols["created_ms"]
        keys = ", ".join(cols.keys())
        marks = ", ".join("?" for _ in cols)
        with self._lock:
            self._conn.execute(
                f"INSERT INTO games({keys}) VALUES({marks})", tuple(cols.values())
            )
            self._conn.commit()
        game = self.get_game(cols["id"])
        if game is None:  # pragma: no cover - insert just succeeded
            raise RuntimeError("game row vanished after insert")
        return game

    def get_game(self, game_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM games WHERE id=?", (game_id,)
            ).fetchone()
        return dict(row) if row else None

    def update_game(self, game_id: str, **cols) -> None:
        if not cols:
            return
        cols = dict(cols)
        cols["updated_ms"] = _now_ms()
        sets = ", ".join(f"{k}=?" for k in cols)
        with self._lock:
            self._conn.execute(
                f"UPDATE games SET {sets} WHERE id=?",
                (*cols.values(), game_id),
            )
            self._conn.commit()

    def list_games(self, status: str | None = None, limit: int = 100) -> list[dict]:
        q = f"SELECT {GAME_PUBLIC_COLUMNS} FROM games"
        args: tuple = ()
        if status:
            q += " WHERE status=?"
            args = (status,)
        q += " ORDER BY updated_ms DESC LIMIT ?"
        args = (*args, limit)
        with self._lock:
            rows = self._conn.execute(q, args).fetchall()
        return [dict(r) for r in rows]

    # --------------------------------------------------------------- moves
    def append_move(
        self,
        game_id: str,
        ply: int,
        uci: str,
        san: str,
        fen_after: str,
        clk_ms: int | None = None,
        hint_used: int = 0,
        took_ms: int | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO moves(game_id, ply, uci, san, fen_after,"
                " clk_ms, hint_used, took_ms) VALUES(?,?,?,?,?,?,?,?)",
                (game_id, ply, uci, san, fen_after, clk_ms, hint_used, took_ms),
            )
            self._conn.commit()

    def set_move_fields(self, game_id: str, ply: int, **fields) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE moves SET {sets} WHERE game_id=? AND ply=?",
                (*fields.values(), game_id, ply),
            )
            self._conn.commit()

    def moves(self, game_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM moves WHERE game_id=? ORDER BY ply", (game_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def truncate_moves(self, game_id: str, keep_plies: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM moves WHERE game_id=? AND ply>?",
                (game_id, keep_plies),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
