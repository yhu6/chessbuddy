# ChessBuddy

A self-hosted chess app for **training against a real engine** and playing
**2-human games** (one screen or over a link), with full game recording in
PGN, hints, takebacks, clocks, and a post-game analysis report.

Backend: **Stockfish 19** (open-source engine, driven over UCI) +
[python-chess](https://github.com/niklasf/python-chess) + FastAPI.
Frontend: vanilla ES modules + [cm-chessboard](https://github.com/shaack/cm-chessboard).
Architecture and rationale: see `DESIGN.md`.

---

## Quick start (works with zero setup)

```bash
cd ~/git/chessbuddy
./setup.sh          # venv + deps; engine optional (MockFish fallback)
./run.sh            # → http://127.0.0.1:8123/
```

If no Stockfish is found, the app runs anyway with the built-in **MockFish**
fallback engine (a tiny UCI engine, clearly badged in the UI header) —
install the real one any time:

```bash
sudo apt install stockfish        # or rerun ./setup.sh to download SF19
./run.sh                          # engine auto-detected at startup
```

Override the engine binary with `CHESSBUDDY_ENGINE=/path/to/uci_engine`.
Playing from another machine? See **"Access from a remote PC that can only
SSH to this host"** below.

## What you can do

| Feature | How |
|---|---|
| **Train vs engine** | New game → *vs Engine*; pick your side (white/black), level 1–10 (Skill Level + targeted UCI_Elo, see DESIGN §7) |
| **2 players, one screen** | *2 Players* (hotseat) — the board flips to the mover |
| **2 players, two screens** | *Online link* — create, share the join URL, play; no accounts (seat tokens live in the URL) |
| **Hints** | 💡 Hint — engine arrow + eval + best line; usage is recorded in the PGN (`[%hint …]`) |
| **Takebacks** | ↩ Takeback (training/hotseat) — undoes your move and the engine's reply |
| **Time controls** | Bullet/Blitz/Rapid/Classical presets, custom base+increment, or no clock at all. Server-authoritative clocks with 1s adjudication |
| **Pause** | ⏸ Pause (instant in hotseat/engine, mutual consent online) |
| **Recording & replay** | Every game is stored as PGN (`⬇ PGN`); replay with ⏮◀▶⏭, arrow keys, move list; paste any external PGN via *Import PGN* |
| **Post-game analysis** | 🔍 Analyze — engine scores every position → eval graph, best/inaccuracy/mistake/blunder badges, and a *why* panel explaining each bad move (forced mate allowed, piece hung along the refutation line, missed win — with the engine's better line and punishment line as board arrows). `?!`/`?`/`??` NAGs + comments baked into the exported PGN |

## Commands

```bash
./run.sh             # start server on 127.0.0.1:8123
./run.sh --lan       # bind 0.0.0.0 to play across your LAN
./run-tests.sh       # pytest suite (62 tests; real-engine test auto-detected)
```

Config via env: `CHESSBUDDY_HOST`, `CHESSBUDDY_PORT`, `CHESSBUDDY_ENGINE`,
`CHESSBUDDY_DB`, `CHESSBUDDY_ENGINE_POOL`, `CHESSBUDDY_HINT_TIME`.
Data lives in `data/chessbuddy.db` (SQLite, WAL) — back it up with `cp`.

## Access from a remote PC that can only SSH to this host

The server binds to `127.0.0.1:8123` by default, so only programs on this
host can reach it — the safe default. If your client PC has no network
route to this host except SSH, forward a local port through an SSH tunnel;
the browser then talks to the app as if it were running on the client.

1. On this host, start the app:

   ```bash
   cd ~/git/chessbuddy && ./run.sh
   ```

2. On the remote PC, open the tunnel and leave it running:

   ```bash
   ssh -N -L 8123:127.0.0.1:8123 yong@<this-host>
   ```

   - `-N` means "tunnel only, no shell". `<this-host>` is the same
     host/IP you normally SSH into; any account with SSH login works.

3. In the remote PC's browser open:

   ```
   http://127.0.0.1:8123/
   ```

Notes:

- **Everything works through the tunnel unchanged.** The page, moves,
  WebSocket push, clocks and PGN downloads all use the browser's own
  address (`location.host`), so no app-side config is needed.
- **Two players on separate PCs** (online mode): each player opens their
  own tunnel with the same command. The shared join link
  (`http://127.0.0.1:8123/#/play/...?t=...`) then works verbatim for both —
  every tunnel maps the player's local `127.0.0.1:8123` to this server.
- **Port busy on the client?** Pick any free local port:
  `ssh -N -L 9000:127.0.0.1:8123 yong@<this-host>` → open
  `http://127.0.0.1:9000/`. The app adapts automatically.
- **Windows clients:** the same command works in PowerShell/Windows
  Terminal (built-in OpenSSH). With PuTTY: *Connection → SSH → Tunnels*,
  Source port `8123`, Destination `127.0.0.1:8123`, click *Add*, then Open.
- **Keep the tunnel alive** on flaky links:
  `ssh -N -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 8123:127.0.0.1:8123 yong@<this-host>`
- `./run.sh --lan` (binding `0.0.0.0`) only helps if the client can reach
  this host's port 8123 directly on the network — with SSH-only access,
  the tunnel is the way, and the default localhost bind is also the
  safer choice (nothing listens on the network except sshd).
- Verified on this host: sshd is up and answers on port 22; the tunnel
  command above is the standard OpenSSH pattern. (The agent account has
  no SSH credentials, so the end-to-end path was verified from the app
  side: all URLs are origin-relative, and the server accepts connections
  on 127.0.0.1:8123.)

## REST API (summary)

```
POST /api/games                      {mode, human_color, level, tc, assist}
GET  /api/games/{id}                 full state (fen, moves, clocks, legal)
POST /api/games/{id}/move            {token, uci}        (409 on illegal)
POST /api/games/{id}/hint            {token}             → move+eval+line
POST /api/games/{id}/takeback        {token}
POST /api/games/{id}/resign          {token, color}
POST /api/games/{id}/pause           {token, resume?}
POST /api/games/{id}/analyze         → eval graph data
GET  /api/games/{id}/pgn             PGN download
POST /api/replays/import             {pgn}
GET  /api/health                     engine identity
WS   /ws/{id}?t=token                live move/clock/game-over push
```

OpenAPI docs at `http://127.0.0.1:8123/docs`.

## Layout

```
backend/   FastAPI app: game.py (rules/clocks), engine.py (UCI pool),
           mock_engine.py (MockFish, speaks real UCI), pgn.py, analysis.py,
           coach.py (move quality + "why" explanations), store.py (SQLite),
           api.py, ws.py, main.py
web/       index.html + js/ (no build step) + vendor/cm-chessboard (pinned)
tests/     pytest: unit, API, engine-integration
engine/    Stockfish binary (downloaded by setup.sh, gitignored)
```

## Notes

- **Port 8123** by default (8000 is taken by another service on this host).
- Game URLs contain secret seat tokens — sharing the link shares control of
  that seat.
- Licenses: our code — Yong's; python-chess (GPL-3.0-or-later) and Stockfish
  (GPL-3) are used server-side; cm-chessboard (MIT) is vendored under
  `web/vendor/`; piece sprites are the Wikimedia set (CC BY-SA 3.0,
  © Colin M.L. Burnett) — keep this attribution if you redistribute.
- E2E: the full UI flow (create → play vs engine → hint → takeback → resign
  → analyze → replay, hotseat, online two-tab play) was driven and verified
  with a real browser against live Stockfish 19.
