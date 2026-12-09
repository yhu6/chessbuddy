# ChessBuddy — Architecture & Design

Status: APPROVED — v1 scope locked 2026-12-08 after Yong's review (decisions in §19)
Author: Han (senior SW dev), for Yong
Date: 2026-12-08
Host context probed: Ubuntu 24.04 (2 vCPU), Python 3.14.9, `uv` present, PyPI reachable,
`stockfish` available via apt (v16), no engine binary installed yet, empty repo.

---

## 1. Purpose & Requirements Traceability

| # | Requirement (Yong's brief) | Addressed in |
|---|---|---|
| R1 | Training (human vs machine) + 2-human gaming | §5 modes; §6 engine; §6.3 hints; §6.4 takebacks; §9 review |
| R2 | Backend powered by an open-source chess engine | §4 D4 (Stockfish via UCI, server-side) |
| R3 | Moves recorded in engine-compatible format for replay | §9 (PGN + SAN + FEN, import/export) |
| R4 | Hint feature | §6.3 (analyzer engine, arrow + eval + line) |
| R5 | Player chooses white or black | §5 (game creation params; board orientation) |
| R6 | Difficulty levels 1–10 | §7 (two-knob mapping, calibrated) |
| R7 | Standard time controls + no-time-limit mode | §8 (bullet/blitz/rapid/classical/custom/unlimited) |

## 2. Scope & Non-Goals (v1)

Non-goals — deliberately excluded so v1 ships and stays verifiable:

- User accounts / ratings / matchmaking. Capability links (unguessable tokens) instead. Future path: v2 auth layer.
- Engine-vs-engine matches, puzzles, tournaments, chat, i18n, sound, mobile app.
- Online-mode takeback (needs a consent flow) — v1.1.

Everything else in the brief is in v1.

## 3. System Architecture

One process, one machine, one SQLite file:

```
 Browser (SPA, no build step)
   │  REST: create game / move / hint / resign / list / PGN import-export
   │  WS (server→client push only): move played, clock, game_over, engine status
   ▼
 FastAPI (uvicorn, Python 3.14)
   ├─ api.py / ws.py ......... routes, WS hub, per-game broadcast + resync
   ├─ game.py ................. authoritative game state machine
   │                            (rules & legality via python-chess; clocks;
   │                             end adjudication: mate/stalemate/draws/flags)
   ├─ engine.py ............... EngineManager: UCI subprocess pool + analyzer
   │                            (+ MockFish fallback when no binary present)
   ├─ difficulty.py ............ level 1–10 → engine settings (probed ranges)
   ├─ clock.py ................. server-authoritative clocks + 1s sweeper task
   ├─ store.py ................. SQLite (WAL): games, moves
   └─ pgn.py ................... PGN build/export/import (python-chess)
   │
   ▼                        ▼
 SQLite file               Stockfish processes (UCI over stdio)
 chessbuddy.db             ≤3 play engines (leased per AI game) + 1 analyzer
                           each: Threads=1, Hash=16MB  (2 vCPU host)
```

Why this shape:

- Rules, recording, and engine I/O all live server-side. The browser is a thin,
  dumb-but-pretty view: it cannot cheat (moves validated server-side), cannot
  desync (WS push + resync), and the engine strength is identical for everyone.
- One process + SQLite = zero ops on the target VM, one command to run, one
  file to back up. Horizontal scale is not a v1 problem; `store.py` isolates
  persistence so Postgres is a drop-in later.

## 4. Technology Decisions & Rationale

### D1 — Backend language: Python 3.14
- **Why:** the decisive dependency is `python-chess` (rules + PGN + UCI client
  in one battle-tested library). Everything else is I/O; the engine does the
  compute, so interpreter speed is irrelevant.
- **Rejected:** Node/Express (would need chess.js for rules plus a separate
  PGN writer plus a hand-rolled UCI client — three glue layers re-implementing
  what python-chess already proves correct); Go (same problem, thinner chess
  ecosystem).

### D2 — Web framework: FastAPI + uvicorn
- **Why:** native asyncio fits the three concurrent concerns (engine
  subprocesses, per-game clocks, WebSocket fan-out); pydantic validates every
  request; auto OpenAPI docs; TestClient makes the API layer unit-testable
  without a server.
- **Rejected:** Flask+socket.io (sync model fights the clock sweeper and async
  engine I/O); Django (batteries we don't need).

### D3 — Rules / PGN / UCI client: python-chess, pinned `chess>=2.0,<3`
- **Why:** legal move generation, SAN/PGN read+write, FEN, draw detection
  (threefold, 50-move, insufficient material), and an async UCI engine wrapper
  (asyncio streams) — exactly requirements R1/R3. Mature (since 2012, still
  maintained; current v2.0.0 supports Python ≥3.11, which we have). License
  GPL-3+ (see §16).
- **Rejected:** implementing rules ourselves — the single highest-bug-risk,
  zero-product-value component in the app. Never hand-write chess legality.

### D4 — Playing engine: Stockfish (open source, GPL-3), driven over UCI
- **Why:** strongest open-source engine, and the only major one with built-in
  strength throttling we need for R6: `Skill Level` 0–20 (deliberate scaled
  errors) and `UCI_LimitStrength`+`UCI_Elo` (target rating). UCI is the
  industry-standard protocol, so we are not locked in.
- **Install:** `apt install stockfish` (v16 on this host). The apt/aliyun
  mirror is the dependable network path here; version 16 vs 19 strength
  difference is irrelevant at human-facing levels (both are superhuman at our
  think budgets). 
- **Escape hatch:** `CHESSBUDDY_ENGINE=/path/to/binary` points EngineManager at
  any UCI engine (official SF19, LC0, …). UCI is the compatibility contract;
  nothing else in the app knows which engine is running.
- **Rejected:** LC0 (needs a GPU we don't have); Maia human-like nets (extra
  model download/serving for a nice-to-have — reconsider for a v2 "human
  trainer"); Stockfish-WASM in the browser (violates R2 "backend powered",
  ships a 30MB+ NNUE to every client, and can't enforce fair server-side
  clocks).

### D5 — Mock engine fallback ("MockFish"): mock mode is the default behavior
- **Why:** if no engine binary is found, the app still runs instantly — a
  deterministic mock engine picks legal moves with a tunable policy
  (random → material-greedy → shallow 2-ply search) implementing levels
  plausibly. **The mock speaks the real UCI protocol over stdio as a separate
  process** — EngineManager has exactly one engine interface, so the real
  protocol path (spawn, handshake, option probing, go/stop) is always
  exercised, including in CI. The UI banners "Engine: MockFish — install
  stockfish for real play". MockFish also answers `go` with material-based
  `score cp` info lines, so hints and post-game analysis work end-to-end
  without Stockfish. Real Stockfish is a drop-in whenever it appears on PATH.

### D6 — Frontend: vanilla ES-module SPA + cm-chessboard v8 (MIT), vendored
- **Why:** no build toolchain (no npm/webpack/vite) — instant to run, trivial
  to audit, nothing to break on Node upgrades. cm-chessboard is dependency-
  free SVG, responsive, and its official extensions give us exactly the v1 UI:
  Arrows (hint arrow), Markers (last move, check highlight), PromotionDialog
  (under-promotion picker).
- **Vendored, pinned copy in `web/vendor/`** (not a CDN link): the app must
  work offline and on LAN play; this host's route to public CDNs is not
  dependable.
- **Rejected:** React/Vue scaffolding (build complexity for a 4-view app);
  lichess chessground (license friction, heavier internals); hand-rolled board
  (duplicated effort, worse accessibility/mobile).

### D7 — Transport: REST for commands, WebSocket for push only
- **Why:** every client→server action (move, hint, resign) is a REST POST —
  one authoritative validation path, trivially testable, and reconnects are
  recovered with a plain `GET /api/games/{id}`. WS carries server→client
  events only (move, clock, game over, engine status) where push matters.
- **Rejected:** full-duplex WS command channel (two validation paths to test,
  replay/repair complexity); SSE (works, but WS is equally simple and already
  needed for clock cadence).

### D8 — Storage: SQLite (WAL mode), stdlib `sqlite3`
- **Why:** single file, zero ops, survives restarts (replay history is R3),
  `cp` backup. `store.py` is the only module touching SQL.
- **Rejected:** Postgres (ops burden, no scale need); JSON files (no queries);
  memory (loses the game history requirement).

### D9 — Setup & run
- `setup.sh`: `uv venv && uv pip install -r requirements.txt` (uv verified on
  host; falls back to `python3 -m venv` + pip), plus `apt install stockfish`
  (prompted, optional — mock engine otherwise).
- `run.sh`: starts uvicorn on 127.0.0.1:8123 (8000 is occupied by another
  service on this shared host); `--lan` flag binds 0.0.0.0 for online mode.
  `run-tests.sh`: pytest suite (engine integration auto-detected).
- Engine on this host: official **Stockfish 19** binary downloaded into
  `engine/` (gitignored) — verified working; MockFish remains the fallback
  for zero-setup environments.

## 5. Game Modes & Flows

- **M1 vs Engine (training core):** choose color (R5), level 1–10 (R6), time
  control (R7). Hints enabled; takebacks enabled (§6.4). If the human picks
  black, the engine (white) moves immediately after creation. Flow per move:
  client POST → server validates legality + turn → persist → broadcast →
  engine thinks ≤ level budget → engine move validated & persisted →
  broadcast.
- **M2 Hotseat (2 humans, one screen):** board flips to the mover; hints and
  takebacks available. No second connection needed.
- **M3 Online (2 humans, 2 screens):** creator gets a game URL containing
  seat tokens; the second player opens the link. Server relays moves/clocks.
  **Hints default OFF** (fairness); the room creator may explicitly enable
  "assistance" at creation, and it is recorded in the game metadata. Takeback
  in online mode needs both-consent → deferred to v1.1.
- **Game state machine:** `created → active → finished`; terminal reasons:
  checkmate, stalemate, resignation, timeout, draw-by-rule, abandoned. All
  adjudication is centralized in `game.py` — one place decides result and the
  PGN `Termination` tag, so UI, WS, and PGN can never disagree.

## 6. Engine Integration

### 6.1 Process model
`EngineManager` owns a pool of play engines (default 3; each `Threads=1`,
`Hash=16MB` — sized for the 2-vCPU host) plus one analyzer. A play engine is
leased to an AI game for its duration (options set once per level); the
analyzer serves hints/evals for all games. Pool exhausted → FIFO queue with a
5s timeout error (hint spam can't fork-bomb the box). Startup: UCI handshake,
probe option ranges (see §7), report engine identity via `/api/health`.

### 6.2 Making a move
`engine.play(board, Limit(time=level_budget, depth=level_cap))` — python-chess
sends `position startpos moves <full history>` each call, so engine state
always matches the recorded game exactly. No incremental state, no drift.

### 6.3 Hints (R4)
Analyzer runs `analyse(position, Limit(time=0.7, depth=15), multipv=1)`:
returns best move (SAN+UCI), score (cp or mate-in-N, mover POV), and the PV
line (first 4 SAN moves). UI: arrow on the board (Arrows extension) + a text
line like "Nf3 (+0.35) — Nf3 d5 c4 e6".
- **Full strength, not game level — rationale:** a tip should be *correct*;
  difficulty governs the opponent, not the advice quality. ("Coach mode at
  game strength" is a cheap future toggle if wanted.)
- **Hint usage is recorded** (`moves.hint_used`, PGN comment `{[%hint Nf3]}`)
  so a later review shows exactly where the student needed help.

### 6.4 Takebacks (training)
In M1/M2 the player can undo the last move pair (engine's + own, so it's the
human's turn again). Move list truncates, PGN regenerates. Takeback count is
logged per game. **Rationale:** the single most-requested training feature —
try a bad idea, see the refutation, take it back. Not in online M3 for v1
(fairness/consent flow is v1.1).

## 7. Difficulty Levels 1–10 (R6)

| Level | Mechanism | Engine settings | Think budget | Intended strength |
|---|---|---|---|---|
| 1 | Skill | Skill 0, depth ≤2 | ≤0.15s | beginner |
| 2 | Skill | Skill 2, depth ≤3 | ≤0.20s | ~1000 |
| 3 | Skill | Skill 5, depth ≤5 | ≤0.30s | ~1200 |
| 4 | Elo | UCI_Elo = probe min (~1350) | ≤0.5s | ~1350 |
| 5 | Elo | UCI_Elo ≈ 1530 | ≤0.5s | ~1550 |
| 6 | Elo | UCI_Elo ≈ 1710 | ≤0.5s | ~1700 |
| 7 | Elo | UCI_Elo ≈ 1890 | ≤0.7s | ~1900 |
| 8 | Elo | UCI_Elo ≈ 2070 | ≤0.7s | ~2100 |
| 9 | Elo | UCI_Elo ≈ 2400 (linear to probe range) | ≤1.0s | ~2400 |
| 10 | Full | LimitStrength off, Skill 20, depth ≤20 | ≤1.5s | maximum |

Rationale for the two-knob hybrid:

- `Skill Level` injects *deliberate, scaled errors* — the right way to make
  an engine feel beatable-but-sane at beginner levels.
- `UCI_Elo` targets a calibrated rating directly — better for mid/high
  levels, but its floor (~1320–1350, version-dependent) is far too strong for
  a true novice, hence the Skill path for levels 1–3.
- UCI_Elo's min/max varies by Stockfish version (≈1350–2850 on SF16-era,
  1320–3190 on newer) → **we probe the option's actual range at startup and
  map levels 4–9 linearly onto it** (min → ~2400). Robust across engine
  versions, including the CHESSBUDDY_ENGINE override.
- Think-time caps do double duty: snappy UX (level 1 answers in <150ms) and a
  hard CPU ceiling on a 2-core host.

## 8. Time Controls & Clocks (R7)

Presets (standard practice, FIDE/online conventions):

| Category | Presets (base+increment) |
|---|---|
| Bullet | 1+0, 1+1, 2+1 |
| Blitz | 3+0, 3+2, 5+0, 5+3 |
| Rapid | 10+0, 10+5, 15+10 |
| Classical | 30+0, 30+20, 60+30, 90+30 |
| Custom | base 15s–180min, increment 0–60s (validated) |
| Unlimited | no clocks at all |

PGN `TimeControl` tag encodes as e.g. `300+5`; unlimited is `-`.

Server-authoritative clock (source of truth — clients only display):

```
games: white_ms, black_ms, turn_started_ms (UTC), active color
on move:  elapsed = now - turn_started
          mover_ms -= elapsed
          if mover_ms <= 0 → flag (timeout adjudication)
          else: mover_ms += increment; turn_started = now
sweeper: asyncio task, 1s tick, scans active timed games, flags expired,
          finalizes + broadcasts
broadcast: clock state rides on every WS event; client interpolates locally
           between syncs for a smooth display
```

- **Why server truth:** immune to client tampering and clock skew between two
  online browsers; a 1s sweeper + event-driven updates gives ≤1s adjudication
  tolerance, which is fine for a casual app and keeps the design dead simple
  (no per-game timers to cancel/reschedule).
- **Timeout adjudication:** flagged player loses on time *unless* the
  opponent has insufficient mating material → draw. (Simplified vs the full
  FIDE "mate possible" clause — noted, acceptable for casual play.)
- **Draw rules:** stalemate auto; fivefold repetition & 75-move auto (forced
  by rule); threefold & 50-move **auto-claimed** — no arbiter UI, matches
  casual-site behavior. 
- **Clocks survive restarts** (state persisted per move).
- Unlimited mode: clock columns NULL, sweeper ignores the game.
- **Pause (in v1, per review):** M1/M2 — instant pause/resume by the
  controlling browser. M3 online — pause is mutual-consent: requester sets
  `pause_requested`; the other seat accepts; either seat resumes. On pause
  the running clock is settled (elapsed deducted from the mover, recorded)
  and the turn timer stops; on resume it restarts at now. The sweeper skips
  paused games. Rationale: casual play needs a coffee button; online consent
  prevents griefing the opponent's clock.

## 9. Recording, Replay & Review (R3)

- **Canonical format: PGN** (Portable Game Notation) — the interchange format
  every chess tool understands (engines, SCID, lichess, chess.com import).
  Movetext in SAN; per-move clock comments in the de-facto lichess form
  `{[%clk 0:02:31]}`; hint usage `{[%hint Nf3]}`.
- **Headers:** standard seven-tag roster plus `TimeControl`, `WhiteElo`/
  `BlackElo` (engine level target), and custom `Mode`, `EngineLevel`,
  `Termination` (normal / time forfeit / resignation / abandoned),
  `Annotator "ChessBuddy"`.
- **Single source of truth:** the `moves` table (ply, uci, san, fen_after,
  clk_ms, eval_cp, hint_used). PGN is *derived* — regenerated on export/finalize
  from the move rows. No dual representations to drift apart.
- **Per-ply FEN snapshots** make replay seeking O(1) and robust (no parser
  re-walk), and give the future eval graph its x-axis for free.
- **Replay UI** (`/replay/{id}`): first/prev/next/last stepper + arrow keys,
  animated board, SAN move list, result header, PGN download/copy.
- **PGN import:** paste/upload any PGN → validated via python-chess →
  review-only session (step through, no play). Catches illegal/corrupt PGNs
  with a readable error.
- **Post-game analysis report (in v1, per review):** on demand
  (`POST /api/games/{id}/analyze`), the analyzer engine scores every position
  (start + after each ply, ~0.25s each, one analysis at a time — 2 vCPU host)
  → per-move centipawn loss from the mover's POV, quality badges
  (Best / inaccuracy `?!` ≥50cp / mistake `?` ≥100cp / blunder `??` ≥250cp),
  an eval graph (white POV) in the replay UI, and `{[%eval …]}` comments
  baked into exported PGN. Progress via `analysis_status` / 
  `analysis_progress`; MockFish's material eval keeps the whole flow
  testable without Stockfish.
- **"Why was that bad?" explanations (coach.py):** the analysis already
  holds the engine's PV for the position before and after each move — the
  before-PV is the better line, the after-PV is the opponent's punishment.
  From the same two analyse calls (zero extra engine time) each move gets:
  `quality` + `loss_cp` (server-side classification, thresholds above),
  `best_san`/`best_line_san` (the alternative), `refut_uci`/`refut_san`/
  `refut_line_san` (the punishment), and a one-sentence `why` — a forced
  mate allowed or missed (from mate scores), a piece hung along the
  punishment line (material walk + static en-prise scan), a missed material
  win on the engine's line, or a plain eval swing. The replay view shows
  the sentence in a why-panel with green (better) / red (punishment) board
  arrows; PGN export adds `?!`/`?`/`??` NAGs plus the sentence as a comment.

## 10. API Surface (draft)

REST (JSON):

```
POST /api/games            {mode, level?, human_color, tc|unlimited, assist?}
                            → {game_id, join_url?, state}
GET  /api/games/{id}        → full state (fen, moves[], clocks, status, result)
POST /api/games/{id}/move   {uci|san}        → state (409 if illegal/off-turn)
POST /api/games/{id}/hint                    → {san,uci,eval_cp,mate,pv_san[]}
POST /api/games/{id}/resign                  → state
POST /api/games/{id}/takeback                → state (M1/M2 only)
GET  /api/games/{id}/pgn                     → text/x-chess-pgn download
GET  /api/games?status=&limit=               → lobby/replay index
POST /api/replays/import    {pgn}            → {game_id} (review-only)
POST /api/games/{id}/analyze                 → 202 {status} (409 if running)
POST /api/games/{id}/pause   {resume?}       → state (M3 needs consent)
GET  /api/health                             → {engine:"stockfish-16"|"mockfish",…}
```

WebSocket `ws /ws/{game_id}?token=` (server→client only):

```
{type:"move",     ply, san, uci, fen, clock:{w_ms,b_ms}}
{type:"clock",    w_ms, b_ms, running:"white|black"}
{type:"engine",   thinking:bool, depth?}
{type:"game_over",result, reason, termination}
```

Reconnect = `GET /api/games/{id}` then reattach; token authorizes the seat
(online mode), else is the shared view token.

## 11. Data Model (SQLite)

```sql
games(id TEXT PK,            -- short shareable code
      mode, status, result, termination,
      white_name, black_name, human_color,
      engine_level INT NULL, assist_allowed INT,
      tc_base_s INT NULL, tc_inc_s INT NULL,
      white_ms INT NULL, black_ms INT NULL, turn_started_ms INT NULL,
      paused INT DEFAULT 0, pause_requested_by TEXT,
      hint_ply INT NULL, takebacks INT DEFAULT 0,
      token_white, token_black,     -- 128-bit, capability URLs
      analysis_status TEXT DEFAULT 'none',   -- none|running|done|failed
      analysis_progress REAL DEFAULT 0,
      start_eval_cp INT NULL, start_eval_mate INT NULL,
      created_ms, updated_ms)
moves(game_id, ply, uci, san, fen_after,
      clk_ms INT NULL, eval_cp INT NULL, eval_mate INT NULL, best_move TEXT,
      quality TEXT NULL,      -- best|good|inaccuracy|mistake|blunder
      loss_cp INT NULL,       -- mover-POV centipawn loss
      best_san TEXT NULL, best_line_san TEXT NULL,
      refut_uci TEXT NULL, refut_san TEXT NULL, refut_line_san TEXT NULL,
      why TEXT NULL,          -- one-sentence explanation of the verdict
      hint_used INT, took_ms INT,
      PRIMARY KEY(game_id, ply))
-- indexes: games(status, updated_ms), moves(game_id)
-- moves gained quality/loss_cp/best_*/refut_*/why columns after v1:
-- old DBs are migrated at startup (PRAGMA table_info + ALTER TABLE ADD COLUMN).
```

## 12. Project Layout

```
chessbuddy/
  DESIGN.md  README.md  requirements.txt
  setup.sh  run.sh  run-tests.sh
  backend/  main.py config.py api.py ws.py game.py clock.py
            engine.py difficulty.py store.py pgn.py
  web/      index.html  app.js api.js board.js ui.js replay.js  style.css
            vendor/cm-chessboard/   (pinned, MIT)
            assets/pieces/          (Wikimedia set, CC BY-SA — attribution)
  tests/    unit/ api/ integration/ e2e/   (pytest + Playwright)
  data/chessbuddy.db                (gitignored)
```

Env vars: `CHESSBUDDY_ENGINE`, `CHESSBUDDY_DB`, `CHESSBUDDY_HOST`,
`CHESSBUDDY_PORT`, `CHESSBUDDY_ENGINE_POOL`.

## 13. Testing Strategy

- **Unit (pytest):** clock math incl. increment & flag edge cases; difficulty
  config builder (incl. probed-range mapping); PGN generation round-trip
  (write → read → same moves) and tag set; draw adjudication matrix; takeback
  semantics.
- **API tests (FastAPI TestClient + FakeEngine):** full games scripted
  deterministically; illegal move → 409; off-turn → 409; wrong token → 404;
  hint payload shape; resign/timeout finalize.
- **Engine integration (auto-skipped if no stockfish binary):** mate-in-1
  position is found; `UCI_Elo`/`Skill` options exist and are applied; engine
  identity reported.
- **E2E (Playwright, headless, mock engine):** create vs-engine game as black
  (engine opens), play 3 moves, request hint (arrow + text present), takeback,
  resign; hotseat 2-move flow; online 2-browser flow with tokens; replay a
  finished game end-to-end with the stepper; PGN download matches SAN list;
  timeout flag using a 2s test time control.
- **Determinism:** Fake/Mock engines make CI independent of engine presence;
  real-engine tests are additive, not blocking.

## 14. Performance & Resource Budget

2-vCPU host is the constraint: ≤3 play engines + 1 analyzer, Threads=1,
Hash=16MB each; AI move ≤1.5s worst case (L10); hint ≤0.9s; WS push <100ms
local; SQLite WAL avoids reader/writer blocking; per-game asyncio lock
serializes mutations (no double-move races in online mode).

## 15. Security & Fairness

- No accounts → seat authorization via unguessable capability tokens in URLs
  (create = own the game). Revocation = start a new game (v1 stance).
- All moves validated server-side against python-chess — client input is
  never trusted, engine input is re-validated too (single choke point).
- Rate limits per game (moves 20/min, hints 6/min) + engine pool cap bound
  CPU abuse; WS heartbeats drop dead connections.
- Online hints off by default (fairness, §5 M3).
- Default bind 127.0.0.1; `--lan` opt-in prints a reminder that the game URLs
  are bearer credentials.
- No user-generated HTML is ever rendered unsanitized (names go through
  textContent / pydantic length caps).

## 16. Licensing

- python-chess: GPL-3.0-or-later; Stockfish: GPL-3. Internal/hosted use of
  the app imposes no obligations. **If we ever distribute the server code,
  the app must be GPL-3** (both libs are linked, not merely communicated-
  with, in the GPL sense) — acceptable, but decide before any public release.
- cm-chessboard: MIT (vendored, license file kept in `web/vendor/`).
- Piece sprites: use the **Wikimedia set (CC BY-SA 3.0)** with attribution in
  README — avoid the prettier "Staunty" sprite whose CC BY-NC-SA is
  non-commercial-only.

## 17. Delivery Plan (after design approval)

Phase 0: scaffold, store, game core (TDD — clock, rules, PGN round-trip).
Phase 1: EngineManager + MockFish + difficulty + vs-engine flow (e2e green).
Phase 2: REST+WS, clocks, hotseat.
Phase 3: hints UI, replay UI, PGN import/export.
Phase 4: online rooms + tokens, pause (all modes).
Phase 5: analysis job + eval graph + quality badges; run scripts, README
(mock quick-start + real-engine steps), full e2e pass, delivery.

v1.1 backlog: ECO opening names, online takeback consent, "coach-strength"
hints, sounds.

## 18. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| python-chess v2.0 API drift from 1.x examples | pin `>=2,<3`; Phase 0 smoke test covers PGN + UCI wrapper first |
| UCI_Elo/option ranges vary by engine version | probe option min/max at startup; map levels onto probed range |
| GitHub/CDN unreachable when vendoring cm-chessboard | vendor it once at build time (I fetch it with fallback paths); commit to repo |
| WS drop during online game | REST resync design (§D7) — reconnect recovers fully |
| Server restart mid-game | all state per-move in SQLite; clocks recompute from `turn_started_ms` |
| Engine subprocess zombies | lifespan shutdown sends `quit`; watchdog reaps on health check |
| SQLite write contention | WAL + per-game lock; single-writer pattern in store.py |

## 19. Review Decisions (resolved 2026-12-08, Yong)

- Q1 Online rooms (M3): **in v1**.
- Q2 Post-game analysis report (eval graph + quality badges): **in v1**.
- Q3 Pause button for timed games: **in v1** — M1/M2 instant, online mutual-consent.
- Q4 Piece sprites: **Wikimedia set** (CC BY-SA, attribution in README).
- Q5 Default bind 127.0.0.1 with explicit `--lan` flag: **yes**.
