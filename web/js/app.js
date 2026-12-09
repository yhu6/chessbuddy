// ChessBuddy SPA: hash router + home view (new game / games list / import).

import { api, saveToken } from "./api.js";
import { enterPlay, leavePlay } from "./play.js";
import { enterReplay, leaveReplay } from "./replay.js";
import { $, el, toast, timeAgo } from "./ui.js";

const LEVEL_INFO = {
  1: "beginner", 2: "~1000", 3: "~1200", 4: "~1350 Elo", 5: "~1550 Elo",
  6: "~1700 Elo", 7: "~1900 Elo", 8: "~2100 Elo", 9: "~2400 Elo", 10: "maximum",
};

const TC_PRESETS = [
  { label: "1+0", cat: "Bullet" }, { label: "2+1", cat: "Bullet" },
  { label: "3+0", cat: "Blitz" }, { label: "3+2", cat: "Blitz" },
  { label: "5+0", cat: "Blitz" }, { label: "5+3", cat: "Blitz" },
  { label: "10+0", cat: "Rapid" }, { label: "10+5", cat: "Rapid" },
  { label: "15+10", cat: "Rapid" },
  { label: "30+0", cat: "Classical" }, { label: "30+20", cat: "Classical" },
  { label: "60+30", cat: "Classical" },
];

let homeTimer = null;
let tcSelection = { base_s: 600, inc_s: 5, unlimited: false };

// ------------------------------------------------------------------ router
function route() {
  const h = location.hash || "#/";
  leavePlay();
  leaveReplay();
  clearInterval(homeTimer);
  homeTimer = null;
  for (const v of ["view-home", "view-play", "view-replay"]) $(v).hidden = true;

  let m;
  if ((m = h.match(/^#\/play\/([a-z0-9]+)(?:\?t=([a-f0-9]+))?/))) {
    enterPlay(m[1], m[2]);
  } else if ((m = h.match(/^#\/replay\/([a-z0-9]+)/))) {
    enterReplay(m[1]);
  } else {
    $("view-home").hidden = false;
    initHome();
    const scroll = decodeURIComponent(h.split("?")[1] || "");
    if (scroll && $(scroll)) $(scroll).scrollIntoView({ behavior: "smooth" });
  }
}

window.addEventListener("hashchange", route);

// ------------------------------------------------------------------ home
async function initHome() {
  loadHealth();
  buildTcChips();
  wireForm();
  await refreshGames();
  if (!homeTimer) homeTimer = setInterval(refreshGames, 10000);
}

async function loadHealth() {
  const badge = $("engineBadge");
  try {
    const h = await api("/health");
    badge.textContent = h.mock
      ? `⚙ MockFish (no engine — install stockfish)`
      : `⚙ ${h.engine}`;
    badge.className = "engine-badge " + (h.mock ? "mock" : "real");
    badge.title = h.mock
      ? "Fallback engine active. Run: sudo apt install stockfish"
      : `Elo ${h.elo_min}–${h.elo_max}`;
  } catch {
    badge.textContent = "⚙ offline";
    badge.className = "engine-badge mock";
  }
}

function buildTcChips() {
  const wrap = $("tcPresets");
  wrap.innerHTML = "";
  for (const p of TC_PRESETS) {
    const chip = el("span", "tc-chip", p.label);
    chip.title = p.cat;
    const [b, i] = p.label.split("+").map(Number);
    if (b * 60 === tcSelection.base_s && i === tcSelection.inc_s && !tcSelection.unlimited) {
      chip.classList.add("on");
    }
    chip.onclick = () => {
      tcSelection = { base_s: b * 60, inc_s: i, unlimited: false };
      $("tcUnlimited").checked = false;
      $("tcMin").value = b;
      $("tcInc").value = i;
      updateTcOut();
      for (const c of wrap.children) c.classList.remove("on");
      chip.classList.add("on");
    };
    wrap.appendChild(chip);
  }
}

function updateTcOut() {
  $("tcOut").textContent = tcSelection.unlimited
    ? "no time limit"
    : `${Math.round(tcSelection.base_s / 60)} min + ${tcSelection.inc_s} s`;
}

function wireForm() {
  const form = $("newGameForm");
  if (form.dataset.wired) return;
  form.dataset.wired = "1";

  const modeChange = () => {
    const mode = form.mode.value;
    $("levelLabel").style.display = mode === "engine" ? "" : "none";
    $("levelInput").style.display = mode === "engine" ? "" : "none";
    $("assistRow").hidden = mode !== "online";
    $("sideLabel").textContent = mode === "hotseat" ? "Board orientation" : "Your side";
    $("sideToggle").style.display = mode === "hotseat" ? "none" : "";
  };
  for (const r of form.querySelectorAll('input[name="mode"]')) r.addEventListener("change", modeChange);
  modeChange();

  $("levelInput").addEventListener("input", () => {
    const v = +$("levelInput").value;
    $("levelOut").textContent = `${v} · ${LEVEL_INFO[v]}`;
  });

  $("tcMin").addEventListener("input", () => {
    tcSelection.base_s = Math.max(15, Math.min(10800, (+$("tcMin").value || 1) * 60));
    tcSelection.unlimited = false;
    $("tcUnlimited").checked = false;
    updateTcOut();
    for (const c of $("tcPresets").children) c.classList.remove("on");
  });
  $("tcInc").addEventListener("input", () => {
    tcSelection.inc_s = Math.max(0, Math.min(60, +$("tcInc").value || 0));
    tcSelection.unlimited = false;
    $("tcUnlimited").checked = false;
    updateTcOut();
    for (const c of $("tcPresets").children) c.classList.remove("on");
  });
  $("tcUnlimited").addEventListener("change", () => {
    tcSelection.unlimited = $("tcUnlimited").checked;
    updateTcOut();
    for (const c of $("tcPresets").children) c.classList.remove("on");
  });

  form.addEventListener("submit", createGame);
  $("importBtn").addEventListener("click", importPgn);
}

async function createGame(ev) {
  ev.preventDefault();
  const form = $("newGameForm");
  const mode = form.mode.value;
  const human_color = form.human_color ? form.querySelector('input[name="human_color"]:checked').value : "white";
  const body = {
    mode,
    human_color,
    level: mode === "engine" ? +$("levelInput").value : null,
    tc: tcSelection.unlimited ? null : { base_s: tcSelection.base_s, inc_s: tcSelection.inc_s },
    assist: mode === "online" ? $("assistChk").checked : false,
    white_name: $("whiteName").value.trim() || null,
    black_name: $("blackName").value.trim() || null,
  };
  try {
    const resp = await api("/games", { method: "POST", body });
    saveToken(resp.game_id, resp.tokens[human_color]);
    if (mode === "online") {
      const hint = $("joinHint");
      hint.hidden = false;
      hint.innerHTML = "";
      hint.appendChild(el("div", null, "Share this link with your opponent:"));
      const url = location.origin + resp.join_url;
      const input = document.createElement("input");
      input.readOnly = true;
      input.value = url;
      input.style.width = "100%";
      hint.appendChild(input);
      const row = el("div");
      const copy = el("button", null, "⧉ Copy link");
      copy.onclick = async () => {
        try { await navigator.clipboard.writeText(url); toast("Link copied", true); }
        catch { input.select(); }
      };
      const go = el("button", "primary", "Start playing →");
      go.onclick = () => { location.hash = `#/play/${resp.game_id}`; };
      row.appendChild(copy);
      row.appendChild(go);
      hint.appendChild(row);
    } else {
      location.hash = `#/play/${resp.game_id}`;
    }
  } catch (e) {
    toast(e.message);
  }
}

async function importPgn() {
  const text = $("pgnInput").value.trim();
  if (!text) return toast("Paste a PGN first");
  try {
    const resp = await api("/replays/import", { method: "POST", body: { pgn: text } });
    location.hash = `#/replay/${resp.game_id}`;
  } catch (e) {
    toast(e.message);
  }
}

async function refreshGames() {
  try {
    const data = await api("/games?limit=40");
    const tbody = $("gamesTableBody");
    tbody.innerHTML = "";
    for (const g of data.games) {
      const tr = document.createElement("tr");
      const modeCell = el("td");
      modeCell.appendChild(el("span", "mode-pill", g.mode));
      tr.appendChild(modeCell);
      tr.appendChild(el("td", null, `${g.white_name} — ${g.black_name}`));
      const res = el("td");
      if (g.status === "active") {
        res.appendChild(el("span", "res-badge live", "in play"));
      } else {
        const r = g.result || "*";
        const badge = el("span", "res-badge" + (r !== "*" ? " w" : ""), r);
        if (r === "1-0") badge.title = g.white_name + " wins";
        else if (r === "0-1") badge.title = g.black_name + " wins";
        else if (r === "1/2-1/2") badge.title = "draw";
        res.appendChild(badge);
      }
      tr.appendChild(res);
      let meta = "";
      if (g.tc_base_s) meta += `${Math.round(g.tc_base_s / 60)}+${g.tc_inc_s || 0}`;
      else meta += "no clock";
      if (g.engine_level) meta += ` · L${g.engine_level}`;
      tr.appendChild(el("td", null, meta));
      tr.appendChild(el("td", null, timeAgo(g.updated_ms)));
      const act = el("td");
      const a = document.createElement("a");
      a.textContent = g.status === "active" ? "open ▸" : "review ▸";
      a.href = g.status === "active" ? `#/play/${g.id}` : `#/replay/${g.id}`;
      act.appendChild(a);
      tr.appendChild(act);
      tbody.appendChild(tr);
    }
    if (!data.games.length) {
      const tr = document.createElement("tr");
      const td = el("td", null, "No games yet — create one!");
      td.colSpan = 6;
      tr.appendChild(td);
      tbody.appendChild(tr);
    }
  } catch { /* ignore */ }
}

route();
