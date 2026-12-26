// api.mjs - 単一オリジン HTTP + SSE 通信クライアント（X-PokeCon-Token 自動付与）

function readToken() {
  const meta = document.querySelector('meta[name="pokecon-token"]');
  return meta ? String(meta.getAttribute("content") || "") : "";
}

const TOKEN = readToken();

export function getToken() {
  return TOKEN;
}

export class ApiError extends Error {
  constructor(status, payload) {
    super((payload && payload.error) || `HTTP ${status}`);
    this.status = status;
    this.code = (payload && payload.code) || "";
    this.payload = payload || {};
  }
}

export async function apiGet(path) {
  const res = await fetch(path, {
    method: "GET",
    headers: { "X-PokeCon-Token": TOKEN },
    cache: "no-store",
  });
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (!res.ok) throw new ApiError(res.status, data);
  return data;
}

export async function apiPost(path, body = {}) {
  const res = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-PokeCon-Token": TOKEN,
    },
    body: JSON.stringify(body),
    cache: "no-store",
  });
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (!res.ok) throw new ApiError(res.status, data);
  return data;
}

export function openEventStream(onEvent, onStatus) {
  const url = `/api/events?token=${encodeURIComponent(TOKEN)}`;
  const es = new EventSource(url);
  const events = [
    "ready",
    "patch_applied",
    "session_synced",
    "session_saved",
    "extension_reloaded",
    "assets_changed",
    "trial_state",
    "record_state",
  ];
  for (const name of events) {
    es.addEventListener(name, (ev) => {
      let data = {};
      try {
        data = ev.data ? JSON.parse(ev.data) : {};
      } catch {
        data = {};
      }
      if (name === "ready" && typeof onStatus === "function") {
        onStatus(true);
      }
      if (typeof onEvent === "function") {
        onEvent(name, data);
      }
    });
  }
  es.onerror = () => {
    if (typeof onStatus === "function") onStatus(false);
  };
  return () => es.close();
}
