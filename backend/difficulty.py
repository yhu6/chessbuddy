"""Difficulty levels 1-10 -> engine settings (DESIGN.md §7).

Two knobs, one table:
  - Levels 1-3: UCI Skill Level (deliberate, scaled errors) + shallow depth
    caps — beatable for novices, fast replies.
  - Levels 4-9: UCI_LimitStrength + UCI_Elo targets, clamped to the range
    probed from the engine at startup (robust across engine versions).
  - Level 10: full strength, capped only by think time.
"""
from __future__ import annotations

import chess
import chess.engine

# (kind, skill, depth_cap, movetime_ms)
_BASE: dict[int, tuple[str, int | None, int, int]] = {
    1: ("skill", 0, 2, 150),
    2: ("skill", 2, 3, 200),
    3: ("skill", 5, 5, 300),
    4: ("elo", None, 8, 500),
    5: ("elo", None, 9, 500),
    6: ("elo", None, 10, 600),
    7: ("elo", None, 11, 700),
    8: ("elo", None, 12, 800),
    9: ("elo", None, 14, 1000),
    10: ("full", None, 20, 1500),
}

_ELO_TARGET = {4: 1350, 5: 1530, 6: 1710, 7: 1890, 8: 2070, 9: 2400}


def level_config(level: int, elo_min: int = 1320, elo_max: int = 3190) -> dict:
    if not isinstance(level, int) or not 1 <= level <= 10:
        raise ValueError("level must be an integer 1..10")
    kind, skill, depth, movetime_ms = _BASE[level]
    cfg: dict = {
        "kind": kind,
        "skill": skill,
        "elo": None,
        "depth": depth,
        "movetime_ms": movetime_ms,
    }
    if kind == "elo":
        elo = min(elo_max, max(elo_min, _ELO_TARGET[level]))
        cfg["elo"] = int(round(elo / 10.0) * 10)
    return cfg


def level_options(level: int, elo_min: int = 1320, elo_max: int = 3190) -> dict:
    """UCI options to configure a play engine for this level."""
    cfg = level_config(level, elo_min, elo_max)
    opts: dict = {"Threads": 1, "Hash": 16}
    if cfg["kind"] == "skill":
        opts["Skill Level"] = cfg["skill"]
    elif cfg["kind"] == "elo":
        opts["Skill Level"] = 20
        opts["UCI_LimitStrength"] = True
        opts["UCI_Elo"] = cfg["elo"]
    else:  # full
        opts["Skill Level"] = 20
        opts["UCI_LimitStrength"] = False
    return opts


def level_limits(level: int) -> chess.engine.Limit:
    cfg = level_config(level)
    return chess.engine.Limit(time=cfg["movetime_ms"] / 1000.0, depth=cfg["depth"])


def level_label(level: int, elo_min: int = 1320, elo_max: int = 3190) -> str:
    cfg = level_config(level, elo_min, elo_max)
    if cfg["kind"] == "skill":
        return "beginner"
    if cfg["kind"] == "full":
        return "maximum"
    return f"~{cfg['elo']} Elo"
