// Play view: board + clocks + controls, driven by server state pushed over
// WebSocket (REST fallback polling). The client never decides legality —
// every move is validated server-side and the state echoes back.

import { api, ApiError, getToken, saveToken } from "./api.js";
import { createBoard } from "./board.js";
import { $, el, toast, fmtClock, clockView, renderMoveList, fmtEval } from "./ui.js";

let ws = null;
let wsAlive = false;
let pollTimer = null;
let clockTimer = null;
let analysisTimer = null;
let currentId = null;
let S = null;            // last server state
let mySeat = null;       // "white" | "black" | null (spectator)
let boardCtx = null;
let destroyed = false;

export function enterPlay(gameId, tokenFromUrl) {
  if (tokenFromUrl) saveToken(gameId, tokenFromUrl);
  destroyed = false;
  currentId = gameId;
  $("view-play").hidden = false;
  boardCtx = createBoard("playBoard", {
    orientation: "white",
    onUserMove: (uci) => submitMove(uci),
  });
  bindControls();
  refresh();
}

export function leavePlay() {
  destroyed = true;
  currentId = null;
  S = null;
  if (ws) { try { ws.close(); } catch { /* ignore */ } ws = null; }
  clearInterval(pollTimer);
  clearInterval(clockTimer);
  clearInterval(analysisTimer);
  pollTimer = clockTimer = analysisTimer = null;
}

async function refresh() {
  try {
    S = await api(`/games/${currentId}`);
    const t = getToken(currentId);
    inferSeat();
    render();
    connectWs(t);
  } catch (e) {
    toast(`Could not load game: ${e.message}`);
  }
}

function inferSeat() {
  // For engine mode the browser owns the human seat; hotseat owns both
  // (null = follow the mover); online is confirmed by the WS hello role.
  if (S.game.mode === "engine") mySeat = S.game.human_color;
  else if (S.game.mode === "hotseat") mySeat = null;
}

function connectWs(token) {
  if (ws || destroyed) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  try {
    ws = new WebSocket(`${proto}://${location.host}/ws/${currentId}${token ? "?t=" + token : ""}`);
  } catch {
    startPolling();
    return;
  }
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "hello") {
        wsAlive = true;
        if (msg.role && msg.role !== "spectator") mySeat = msg.role;
        render();
      } else if (msg.type === "state") {
        S = msg.state;
        render(msg.reason);
      } else if (msg.type === "engine") {
        S && (S.engine_thinking = msg.thinking);
        renderEngineStatus();
      }
    } catch { /* ignore */ }
  };
  ws.onclose = () => {
    ws = null;
    wsAlive = false;
    if (!destroyed) {
      setTimeout(() => { if (!destroyed && !ws) connectWs(getToken(currentId)); }, 1500);
      startPolling();
    }
  };
  ws.onerror = () => { try { ws && ws.close(); } catch { /* ignore */ } };
}

function startPolling() {
  if (pollTimer || destroyed) return;
  pollTimer = setInterval(async () => {
    if (wsAlive) { clearInterval(pollTimer); pollTimer = null; return; }
    try {
      const st = await api(`/games/${currentId}`);
      S = st;
      render();
    } catch { /* ignore */ }
  }, 2500);
}

// ------------------------------------------------------------------ actions
async function submitMove(uci) {
  const token = getToken(currentId);
  try {
    await api(`/games/${currentId}/move`, { method: "POST", body: { token, uci } });
    boardCtx.clearArrows();
    $("hintPanel").hidden = true;
  } catch (e) {
    if (e instanceof ApiError) {
      toast(e.message);
      refresh(); // resync the board to server truth
    }
  }
}

async function hint() {
  const token = getToken(currentId);
  try {
    const h = await api(`/games/${currentId}/hint`, { method: "POST", body: { token } });
    boardCtx.showHintArrow(h.uci);
    const panel = $("hintPanel");
    panel.hidden = false;
    const ev = h.mate !== null && h.mate !== undefined
      ? `mate in ${Math.abs(h.mate)}`
      : fmtEval(h.eval_cp, null) || "even";
    const side = h.eval_cp !== null && h.eval_cp !== undefined
      ? (h.eval_cp > 30 ? " (better for White)" : h.eval_cp < -30 ? " (better for Black)" : "")
      : "";
    panel.innerHTML = "";
    panel.appendChild(el("span", "san", h.san || h.uci));
    panel.appendChild(el("span", "ev", `${ev}${side} · d${h.depth}`));
    if (h.pv_san && h.pv_san.length) {
      panel.appendChild(el("div", "pv", "line: " + h.pv_san.slice(0, 5).join(" ")));
    }
  } catch (e) {
    toast(e.message);
  }
}

async function takeback() {
  try {
    await api(`/games/${currentId}/takeback`, { method: "POST", body: { token: getToken(currentId) } });
  } catch (e) {
    toast(e.message);
  }
}

async function resign() {
  if (!confirm("Resign the game?")) return;
  const color = mySeat || (S.turn === "white" ? "black" : "white");
  // hotseat: resign the side to move; online/engine: own seat
  const resignColor = S.game.mode === "hotseat" ? S.turn : color;
  try {
    await api(`/games/${currentId}/resign`, { method: "POST", body: { token: getToken(currentId), color: resignColor } });
  } catch (e) {
    toast(e.message);
  }
}

async function pauseToggle() {
  const resume = S.game.paused === 1;
  try {
    const r = await api(`/games/${currentId}/pause`, { method: "POST", body: { token: getToken(currentId), resume } });
    if (S.game.mode === "online" && !resume && r && r.paused !== true) {
      // request sent, waiting for opponent
    }
  } catch (e) {
    toast(e.message);
  }
}

async function acceptPauseRequest() {
  try {
    await api(`/games/${currentId}/pause`, { method: "POST", body: { token: getToken(currentId) } });
  } catch (e) {
    toast(e.message);
  }
}

async function analyzeGame() {
  try {
    await api(`/games/${currentId}/analyze`, { method: "POST", body: {} });
    pollAnalysis();
  } catch (e) {
    toast(e.message);
  }
}

function pollAnalysis() {
  const panel = $("analyzePanel");
  panel.hidden = false;
  panel.innerHTML = "";
  panel.appendChild(el("div", null, "Analyzing…"));
  const bar = el("div", "progress-bar");
  bar.appendChild(el("i"));
  panel.appendChild(bar);
  clearInterval(analysisTimer);
  analysisTimer = setInterval(async () => {
    try {
      const st = await api(`/games/${currentId}`);
      const g = st.game;
      if (g.analysis_status === "running") {
        bar.firstChild.style.width = Math.round(g.analysis_progress * 100) + "%";
        S = st;
      } else {
        clearInterval(analysisTimer);
        analysisTimer = null;
        if (g.analysis_status === "done") {
          panel.hidden = true;
          location.hash = `#/replay/${currentId}`;
        } else {
          panel.innerHTML = "";
          panel.appendChild(el("div", null, "Analysis failed — try again."));
        }
      }
    } catch { /* ignore */ }
  }, 900);
}

// ------------------------------------------------------------------ render
function bindControls() {
  $("btnHint").onclick = hint;
  $("btnTakeback").onclick = takeback;
  $("btnResign").onclick = resign;
  $("btnPause").onclick = pauseToggle;
  $("btnPgn").href = `/api/games/${currentId}/pgn`;
}

function render(reason) {
  if (!S || destroyed) return;
  const g = S.game;

  // names + clocks
  $("nameWhite").textContent = g.white_name;
  $("nameBlack").textContent = g.black_name;
  $("timeWhite").style.display = S.clocks ? "" : "none";
  $("timeBlack").style.display = S.clocks ? "" : "none";
  tickClocks();
  if (!clockTimer && S.clocks) {
    clockTimer = setInterval(tickClocks, 120);
  }

  // board
  const orient = desiredOrientation();
  boardCtx.setOrientation(orient);
  boardCtx.setPosition(S.fen, reason !== "takeback");
  boardCtx.markLastMove(S.last_move, S.check_square);

  // input enablement
  const active = g.status === "active" && !g.paused;
  let canMove = false, color = null;
  if (active) {
    if (g.mode === "engine") {
      canMove = S.turn === g.human_color;
      color = g.human_color;
    } else if (g.mode === "online") {
      canMove = mySeat !== null && S.turn === mySeat;
      color = mySeat;
    } else { // hotseat
      canMove = true;
      color = null;
    }
  }
  if (canMove) boardCtx.setLegal(S.legal, color);
  else boardCtx.disableInput();

  // move list
  renderMoveList($("playMoves"), S.moves, { currentPly: S.moves.length ? S.moves[S.moves.length - 1].ply : -1 });

  // header/footer status
  renderEngineStatus();

  // controls visibility
  const finished = g.status !== "active";
  $("btnHint").disabled = finished || !hintsAllowed();
  $("btnTakeback").disabled = finished || g.mode === "online";
  $("btnPause").disabled = finished || !S.clocks;
  $("btnPause").textContent = g.paused ? "▶ Resume" : "⏸ Pause";
  $("btnResign").disabled = finished;

  // pause consent banner (online)
  const banner = $("pauseBanner");
  if (g.pause_requested_by && !g.paused && g.mode === "online") {
    banner.hidden = false;
    banner.innerHTML = "";
    banner.appendChild(el("span", null, `${g.pause_requested_by === "white" ? g.white_name : g.black_name} requests a pause.`));
    const b = el("button", null, "Accept");
    b.onclick = acceptPauseRequest;
    banner.appendChild(b);
  } else if (g.paused) {
    banner.hidden = false;
    banner.innerHTML = "";
    banner.appendChild(el("span", null, "Game paused — clocks stopped."));
  } else {
    banner.hidden = true;
  }

  // game over banner
  const gb = $("gameBanner");
  if (finished) {
    gb.hidden = false;
    gb.innerHTML = "";
    gb.appendChild(el("div", null, resultText(g)));
    gb.appendChild(el("div", "sub", `${g.reason || ""} · ${g.termination || ""}`));
    const row = el("div", "row-btns");
    if (g.analysis_status !== "done") {
      const b1 = el("button", "primary", "🔍 Analyze game");
      b1.onclick = analyzeGame;
      row.appendChild(b1);
    }
    const b2 = el("button", null, "📖 Review moves");
    b2.onclick = () => { location.hash = `#/replay/${currentId}`; };
    row.appendChild(b2);
    const b3 = el("button", null, "⬅ New game");
    b3.onclick = () => { location.hash = "#/"; };
    row.appendChild(b3);
    gb.appendChild(row);
    if (g.analysis_status === "running" && !analysisTimer) pollAnalysis();
  } else {
    gb.hidden = true;
  }
}

function desiredOrientation() {
  if (!S) return "white";
  if (S.game.mode === "engine") return S.game.human_color;
  if (S.game.mode === "online") return mySeat || "white";
  // hotseat: flip to the mover
  return S.turn;
}

function hintsAllowed() {
  if (!S) return false;
  if (S.game.status !== "active") return false;
  if (S.game.mode === "online") return !!S.game.assist_allowed;
  return true;
}

function renderEngineStatus() {
  const f = $("playFooter");
  f.innerHTML = "";
  if (!S) return;
  const g = S.game;
  if (g.status !== "active") {
    f.appendChild(el("span", null, resultText(g)));
    return;
  }
  if (g.paused) {
    f.appendChild(el("span", null, "⏸ paused"));
    return;
  }
  const dot = el("span", "turn-dot" + (S.turn === "black" ? " black" : ""));
  f.appendChild(dot);
  f.appendChild(el("span", null, `${S.turn === "white" ? g.white_name : g.black_name} to move`));
  if (g.mode === "engine" && S.level_label) {
    f.appendChild(el("span", null, `· engine ${S.level_label}`));
  }
  if (g.mode === "online") {
    f.appendChild(el("span", null, `· you: ${mySeat || "spectator"}`));
  }
  if (S.engine_thinking) {
    f.appendChild(el("span", "thinking", "· engine thinking…"));
  }
}

function tickClocks() {
  if (!S || !S.clocks || destroyed) return;
  const cv = clockView(S.clocks);
  for (const side of ["white", "black"]) {
    const span = $(side === "white" ? "timeWhite" : "timeBlack");
    const row = $(side === "white" ? "clockWhite" : "clockBlack");
    span.textContent = fmtClock(cv[side + "_ms"]);
    span.classList.toggle("low", cv[side + "_ms"] < 30000);
    row.classList.toggle("active", cv.running === side);
  }
}

function resultText(g) {
  const r = g.result || "*";
  if (r === "1-0") return `${g.white_name} wins 1–0`;
  if (r === "0-1") return `${g.black_name} wins 0–1`;
  if (r === "1/2-1/2") return "Draw ½–½";
  return "Game in progress";
}
