// Replay/review view: step through a recorded game, eval graph, quality
// badges, PGN export/copy, on-demand analysis (DESIGN.md §9).

import { api, getToken } from "./api.js";
import { createBoard } from "./board.js";
import { $, el, toast, renderMoveList, moveQuality } from "./ui.js";

let S = null;
let boardCtx = null;
let ply = 0;          // 0 = start position, N = after last move
let analysisTimer = null;
let currentId = null;
let destroyed = false;

export function enterReplay(gameId) {
  destroyed = false;
  currentId = gameId;
  ply = 0;
  $("view-replay").hidden = false;
  boardCtx = createBoard("replayBoard", { orientation: "white", onUserMove: () => {} });
  boardCtx.disableInput();
  bindControls();
  load();
}

export function leaveReplay() {
  destroyed = true;
  clearInterval(analysisTimer);
  analysisTimer = null;
  currentId = null;
  S = null;
  document.removeEventListener("keydown", keyHandler);
}

async function load() {
  try {
    S = await api(`/games/${currentId}`);
    ply = S.moves.length;
    render();
    if (S.game.analysis_status === "running") pollAnalysis();
  } catch (e) {
    toast(`Could not load game: ${e.message}`);
  }
}

function bindControls() {
  $("stFirst").onclick = () => setPly(0);
  $("stPrev").onclick = () => setPly(Math.max(0, ply - 1));
  $("stNext").onclick = () => setPly(Math.min(S ? S.moves.length : 0, ply + 1));
  $("stLast").onclick = () => setPly(S ? S.moves.length : 0);
  $("replayMoves").onclick = (ev) => {
    const li = ev.target.closest("li");
    if (li) setPly(+li.dataset.ply);
  };
  $("replayPgn").href = `/api/games/${currentId}/pgn`;
  $("replayCopy").onclick = copyPgn;
  $("replayAnalyze").onclick = analyze;
  $("evalGraph").onclick = graphClick;
  document.addEventListener("keydown", keyHandler);
}

function keyHandler(ev) {
  if ($("view-replay").hidden) return;
  if (ev.key === "ArrowLeft") { setPly(Math.max(0, ply - 1)); ev.preventDefault(); }
  else if (ev.key === "ArrowRight") { setPly(Math.min(S.moves.length, ply + 1)); ev.preventDefault(); }
  else if (ev.key === "Home") setPly(0);
  else if (ev.key === "End") setPly(S.moves.length);
}

async function copyPgn() {
  try {
    const res = await fetch(`/api/games/${currentId}/pgn`);
    const text = await res.text();
    await navigator.clipboard.writeText(text);
    toast("PGN copied to clipboard", true);
  } catch {
    toast("Copy failed — use the download button");
  }
}

async function analyze() {
  try {
    await api(`/games/${currentId}/analyze`, { method: "POST", body: {} });
    pollAnalysis();
  } catch (e) {
    toast(e.message);
  }
}

function pollAnalysis() {
  $("replayAnalyze").disabled = true;
  clearInterval(analysisTimer);
  analysisTimer = setInterval(async () => {
    try {
      const st = await api(`/games/${currentId}`);
      const g = st.game;
      S = st;
      if (g.analysis_status === "running") {
        $("replayAnalysisNote").textContent =
          `Analyzing… ${Math.round(g.analysis_progress * 100)}%`;
      } else {
        clearInterval(analysisTimer);
        analysisTimer = null;
        $("replayAnalyze").disabled = false;
        if (g.analysis_status === "done") {
          $("replayAnalysisNote").textContent = "";
          ply = S.moves.length;
          render();
        } else {
          $("replayAnalysisNote").textContent = "Analysis failed — try again.";
        }
      }
    } catch { /* ignore */ }
  }, 900);
}

function setPly(p) {
  if (!S) return;
  ply = Math.max(0, Math.min(S.moves.length, p));
  render();
}

// ------------------------------------------------------------------ render
function render() {
  if (!S || destroyed) return;
  const g = S.game;
  const N = S.moves.length;

  // header
  const head = $("replayHead");
  head.innerHTML = "";
  head.appendChild(el("b", null, `${g.white_name} — ${g.black_name}`));
  const tc = g.tc_base_s ? ` · ${fmtTc(g)}` : " · no clock";
  const lvl = g.engine_level ? ` · engine L${g.engine_level}` : "";
  const res = g.result && g.result !== "*" ? ` · ${g.result}` : "";
  head.appendChild(el("span", null, `${tc}${lvl}${res} · ${g.reason || "replay"}`));

  // board position at ply
  const fen = ply === 0 ? null : S.moves[ply - 1].fen_after;
  if (fen) boardCtx.setPosition(fen, true);
  else boardCtx.setPosition("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", false);
  const last = ply > 0 ? S.moves[ply - 1].uci : null;
  let checkSquare = null;
  if (ply > 0 && S.moves[ply - 1] === S.moves[N - 1]) checkSquare = S.check_square;
  boardCtx.markLastMove(last, checkSquare);

  // analysis arrows for the current move (green = better, red = punishment)
  const analyzed = g.analysis_status === "done";
  const cur = ply > 0 ? S.moves[ply - 1] : null;
  if (analyzed && cur && cur.quality) {
    boardCtx.showAnalysisArrows(cur.best_move, cur.refut_uci);
  } else {
    boardCtx.showAnalysisArrows(null, null);
  }

  // move list
  renderMoveList($("replayMoves"), S.moves, {
    currentPly: ply,
    showBadges: analyzed,
    startEval: g.start_eval_cp,
  });
  $("legend").hidden = !analyzed;

  // explanation panel for the current move
  renderWhy(cur, analyzed);

  // stepper
  $("stPos").textContent = `${ply} / ${N}`;

  // eval graph
  $("evalGraphWrap").hidden = !analyzed;
  if (analyzed) drawGraph();

  // analyze button
  $("replayAnalyze").hidden = g.status !== "finished" || analyzed;
  $("replayFooter").innerHTML = "";
  $("replayFooter").appendChild(el("span", null, analyzed
    ? "Click the graph or the move list to jump; ←/→ keys step."
    : "Press Analyze to get evals, quality badges and the eval graph."));
}

function fmtTc(g) {
  const m = Math.round(g.tc_base_s / 60);
  return `${m}+${g.tc_inc_s || 0}`;
}

// ------------------------------------------------------------------ why panel
const QUALITY_LABEL = {
  best: "best", good: "good", inaccuracy: "inaccuracy",
  mistake: "mistake", blunder: "blunder",
};
const QUALITY_GLYPH = { best: "★", good: "", inaccuracy: "?!", mistake: "?", blunder: "??" };

function renderWhy(m, analyzed) {
  const box = $("replayWhy");
  if (!analyzed || !m || !m.quality) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = "";

  const num = Math.ceil(m.ply / 2);
  const dot = m.ply % 2 === 1 ? `${num}.` : `${num}...`;
  const head = el("div", "why-head");
  head.appendChild(el("span", "why-san", `${dot} ${m.san}`));
  const glyph = QUALITY_GLYPH[m.quality] || "";
  const label = QUALITY_LABEL[m.quality] || m.quality;
  head.appendChild(el("span", `q ${m.quality}`, glyph ? `${glyph} ${label}` : label));
  box.appendChild(head);

  if (m.why) box.appendChild(el("p", "why-text", m.why));

  if (m.quality !== "best" && m.best_san) {
    const p = el("p", "why-line");
    p.appendChild(el("span", null, "Better was "));
    p.appendChild(el("b", null, m.best_san));
    if (m.best_line_san) p.appendChild(el("span", null, `  (${m.best_line_san})`));
    box.appendChild(p);
  }
  if (m.quality === "inaccuracy" || m.quality === "mistake" || m.quality === "blunder") {
    if (m.refut_line_san) {
      const p = el("p", "why-line refut");
      p.appendChild(el("span", null, "Punished by "));
      p.appendChild(el("b", null, m.refut_line_san));
      box.appendChild(p);
    }
    if (m.loss_cp !== null && m.loss_cp !== undefined) {
      box.appendChild(el("p", "why-meta", `eval swing −${(m.loss_cp / 100).toFixed(1)} for the mover`));
    }
  }
}

function drawGraph() {
  const g = S.game;
  const svg = $("evalGraph");
  const W = 400, H = 96, MID = H / 2;
  const evals = [g.start_eval_cp ?? 0, ...S.moves.map((m) => m.eval_cp)];
  const N = evals.length;
  const clamp = (v) => Math.max(-600, Math.min(600, v));
  const px = (i) => (N <= 1 ? 0 : (i / (N - 1)) * W);
  const py = (v) => MID - (clamp(v) / 600) * (MID - 6);

  let parts = [];
  // zero axis
  parts.push(`<line x1="0" y1="${MID}" x2="${W}" y2="${MID}" stroke="#39415a" stroke-width="1"/>`);
  // area above/below axis
  const pts = evals.map((v, i) => `${px(i).toFixed(1)},${py(v ?? 0).toFixed(1)}`);
  parts.push(`<polygon points="0,${MID} ${pts.join(" ")} ${W},${MID}" fill="rgba(77,163,255,.15)" stroke="none"/>`);
  parts.push(`<polyline points="${pts.join(" ")}" fill="none" stroke="#4da3ff" stroke-width="1.8"/>`);
  // current ply marker
  const cx = px(ply).toFixed(1), cy = py(evals[ply] ?? 0).toFixed(1);
  parts.push(`<circle cx="${cx}" cy="${cy}" r="4" fill="#f5a623" stroke="#14171f" stroke-width="1.5"/>`);
  svg.innerHTML = parts.join("");
}

function graphClick(ev) {
  if (!S) return;
  const svg = $("evalGraph");
  const rect = svg.getBoundingClientRect();
  const x = (ev.clientX - rect.left) / rect.width;
  const N = S.moves.length;
  const approx = Math.round(x * N);
  setPly(Math.max(0, Math.min(N, approx)));
}
