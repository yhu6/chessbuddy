// DOM helpers, clock rendering, move list, toasts.

export function $(id) { return document.getElementById(id); }

export function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

let toastTimer = null;
export function toast(msg, ok = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (ok ? " ok" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 3600);
}

export function fmtClock(ms) {
  if (ms === null || ms === undefined) return "--:--";
  ms = Math.max(0, ms);
  const h = Math.floor(ms / 3600000);
  const m = Math.floor((ms % 3600000) / 60000);
  const s = Math.floor((ms % 60000) / 1000);
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  if (m === 0 && ms < 20000) {
    const t = (ms / 1000).toFixed(1);
    return t.startsWith("0") ? t : `${s}s`;
  }
  return `${m}:${String(s).padStart(2, "0")}`;
}

// Server-authoritative clocks, interpolated locally between syncs (§8).
export function clockView(clocks) {
  if (!clocks) return null;
  const now = Date.now();
  const view = {
    white_ms: clocks.white_ms,
    black_ms: clocks.black_ms,
    running: null,
    paused: clocks.paused,
  };
  if (clocks.running && !clocks.paused && clocks.turn_started_ms) {
    const elapsed = Math.max(0, now - clocks.turn_started_ms);
    view[clocks.running + "_ms"] -= elapsed;
    view.running = clocks.running;
  }
  return view;
}

export function fmtEval(cp, mate) {
  if (mate !== null && mate !== undefined) return `#${mate}`;
  if (cp === null || cp === undefined) return "";
  const p = cp / 100;
  if (Math.abs(p) >= 900) return p > 0 ? "+M" : "-M";
  return (p > 0 ? "+" : "") + p.toFixed(1);
}

export function renderMoveList(container, moves, { currentPly = -1, showBadges = false, startEval = null } = {}) {
  container.innerHTML = "";
  for (const m of moves) {
    const li = el("li");
    if (m.ply === currentPly) li.classList.add("cur");
    if (m.hint_used) li.classList.add("hinted");
    const num = Math.ceil(m.ply / 2);
    li.appendChild(el("span", "num", m.ply % 2 === 1 ? num + "." : ""));
    const san = el("span", "san", m.san);
    li.appendChild(san);
    if (showBadges) {
      const q = moveQuality(m, moves, startEval);
      if (q) san.classList.add("q", q);
    }
    if (m.took_ms !== null && m.took_ms !== undefined) {
      li.appendChild(el("span", "took", (m.took_ms / 1000).toFixed(1) + "s"));
    }
    li.dataset.ply = m.ply;
    container.appendChild(li);
  }
  container.scrollTop = container.scrollHeight;
}

// centipawn-loss quality from white-POV evals (DESIGN.md §9).
// The server now computes this during analysis (moves[].quality); the local
// version stays as a fallback for games analyzed before that column existed.
export function moveQuality(m, moves, startEval) {
  if (m.quality) return m.quality;
  if (m.eval_cp === null || m.eval_cp === undefined) return null;
  const prev = m.ply === 1
    ? (startEval !== null && startEval !== undefined ? startEval : 0)
    : moves[m.ply - 2].eval_cp;
  if (prev === null || prev === undefined) return null;
  const moverWhite = m.ply % 2 === 1;
  const sign = moverWhite ? 1 : -1;
  if (m.best_move && m.best_move === m.uci) return "best";
  const loss = (prev - m.eval_cp) * sign;
  if (loss >= 250) return "blunder";
  if (loss >= 100) return "mistake";
  if (loss >= 50) return "inaccuracy";
  return null;
}

export function timeAgo(ms) {
  const s = Math.floor((Date.now() - ms) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
}
