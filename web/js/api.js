// REST client + token storage. Tokens are capability URLs (DESIGN.md §15):
// kept in sessionStorage, also accepted via ?t= in the hash for sharing.

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || `request failed (${status})`);
    this.status = status;
  }
}

export async function api(path, opts = {}) {
  const init = { headers: {} };
  if (opts.method) init.method = opts.method;
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch("/api" + path, init);
  if (!res.ok) {
    let detail = "";
    try {
      const j = await res.json();
      detail = j.detail || JSON.stringify(j);
    } catch { /* ignore */ }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return null;
  return res.json();
}

export function saveToken(gameId, token) {
  try { sessionStorage.setItem("cb_t_" + gameId, token); } catch { /* ignore */ }
}

export function getToken(gameId) {
  try {
    return sessionStorage.getItem("cb_t_" + gameId) || null;
  } catch {
    return null;
  }
}

export function currentSeatToken(gameId, state) {
  const t = getToken(gameId);
  if (!t || !state) return t || null;
  if (t === state.game.token_white) return t; // not exposed, but cheap guard
  return t;
}
