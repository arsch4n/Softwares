// Shared by background.js (importScripts / script list), popup and options.
const X = globalThis.browser || globalThis.chrome;
const APP_ID = "crimson-download-manager";
const PORTS = Array.from({ length: 21 }, (_, i) => 38427 + i);
const DEFAULTS = {
  enabled: true, minSizeMB: 0, excludedHosts: [], typeMode: "all",
  types: ["zip", "7z", "rar", "gz", "tgz", "xz", "dmg", "pkg", "iso", "exe", "msi", "apk", "mp4", "mkv", "mov", "avi", "webm", "mp3", "flac", "wav", "pdf"],
};
const store = {
  get: (keys) => new Promise((res) => X.storage.local.get(keys, res)),
  set: (o) => new Promise((res) => X.storage.local.set(o, res)),
  remove: (k) => new Promise((res) => X.storage.local.remove(k, res)),
};
async function getCfg() { return Object.assign({}, DEFAULTS, await store.get(null)); }

async function ping(port, ms) {
  const c = new AbortController();
  const t = setTimeout(() => c.abort(), ms || 800);
  try {
    const r = await fetch("http://127.0.0.1:" + port + "/api/ping", { signal: c.signal });
    const j = await r.json();
    return j && j.app === APP_ID ? j : null;
  } catch (e) { return null; } finally { clearTimeout(t); }
}
let missUntil = 0;
async function findApp() {
  const { port } = await store.get("port");
  if (port) { const j = await ping(port); if (j) return j.port; }
  if (Date.now() < missUntil) return null;               // don't rescan on every download while the app is closed
  const hits = await Promise.all(PORTS.map((p) => ping(p, 700)));
  const hit = hits.find(Boolean);
  if (hit) { await store.set({ port: hit.port }); return hit.port; }
  missUntil = Date.now() + 8000;
  return null;
}
async function call(path, body) {
  const c = await getCfg();
  const port = await findApp();
  if (!port) throw new Error("app-not-running");
  const r = await fetch("http://127.0.0.1:" + port + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-CDM-Token": c.token || "" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (r.status === 401) { await store.remove("token"); throw new Error("not-paired"); }
  if (!r.ok) throw new Error("http-" + r.status);
  return r.json();
}
