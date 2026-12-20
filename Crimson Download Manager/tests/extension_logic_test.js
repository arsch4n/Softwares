const vm = require("vm"), fs = require("fs"), path = require("path"), cp = require("child_process"), crypto = require("crypto"), os = require("os");
const ROOT = path.resolve(__dirname, ".."), EXT = ROOT + "/extension";   // runs the extension's real JS against server.py with a mocked chrome.* API
const EXT_ORIGIN = "chrome-extension://abcdefghijklmnopabcdefghijklmnop";
const results = [];
const check = (n, c, x) => results.push([c ? "PASS" : "FAIL", n, c ? "" : JSON.stringify(x)]);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  // test origin + server are started by a python helper that prints ports
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "cdmx_"));
  const helper = cp.spawn("python3", ["-c", `
import sys,os,re,subprocess,time
sys.path.insert(0,r"${ROOT}/tests"); import origin
org=origin.start(); print("ORIGIN",org.server_address[1],flush=True)
env=dict(os.environ,CDM_DATA_DIR="${tmp}/data",CDM_BACKOFF_SCALE="0.05")
p=subprocess.Popen([sys.executable,"${ROOT}/server.py"],stdout=subprocess.PIPE,env=env,text=True)
print("SERVER",re.match(r"CDM_READY (\\d+)",p.stdout.readline()).group(1),flush=True)
for line in sys.stdin:
    if line.strip()=="kill": p.terminate(); p.wait(); print("KILLED",flush=True)
    if line.strip()=="log":
        import json; print("LOG",json.dumps([(a,b.get("Cookie"),b.get("Referer"),b.get("User-Agent"),b.get("Range")) for a,b,_ in origin.LOG]),flush=True)
`], { stdio: ["pipe", "pipe", "inherit"] });
  const lines = []; let buf = "";
  helper.stdout.on("data", (d) => { buf += d; let i; while ((i = buf.indexOf("\n")) >= 0) { lines.push(buf.slice(0, i)); buf = buf.slice(i + 1); } });
  const waitLine = async (prefix) => { for (let i = 0; i < 200; i++) { const l = lines.find((x) => x.startsWith(prefix)); if (l) { lines.splice(lines.indexOf(l), 1); return l.slice(prefix.length + 1); } await sleep(50); } throw new Error("no " + prefix); };
  const OP = await waitLine("ORIGIN"), SP = await waitLine("SERVER");
  const O = "http://127.0.0.1:" + OP, B = "http://127.0.0.1:" + SP;
  const html = await (await fetch(B + "/")).text();
  const UI = /name="cdm-token" content="([^"]+)"/.exec(html)[1];
  const ui = async (p, body) => (await fetch(B + p, { method: body === undefined ? "GET" : "POST", headers: { "X-CDM-Token": UI, "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) })).json();
  await ui("/api/settings", { downloadDir: tmp + "/dl" });

  // mock browser environment
  const mem = {}; const handlers = { created: null, menu: null, msg: null, installed: [], startup: [] }; const calls = { cancel: [], erase: [], badge: [] };
  const activeMenus = new Set(); const menuState = { dupErrors: 0, uncheckedErrors: 0, lastErr: null, pendingRead: false };
  const runtimeObj = { id: "abcdefghijklmnopabcdefghijklmnop",
    onInstalled: { addListener: (f) => handlers.installed.push(f) }, onStartup: { addListener: (f) => handlers.startup.push(f) },
    onMessage: { addListener: (f) => (handlers.msg = f) }, sendMessage: (m, cb) => handlers.msg(m, {}, cb), openOptionsPage() {} };
  Object.defineProperty(runtimeObj, "lastError", { get() { menuState.pendingRead = false; return menuState.lastErr; } });
  const chrome = {
    runtime: runtimeObj,
    storage: { local: {
      get: (k, cb) => cb(k == null ? { ...mem } : typeof k === "string" ? (k in mem ? { [k]: mem[k] } : {}) : Object.fromEntries(Object.entries(mem).filter(([a]) => k.includes(a)))),
      set: (o, cb) => { Object.assign(mem, o); cb && cb(); }, remove: (k, cb) => { delete mem[k]; cb && cb(); } } },
    downloads: { onCreated: { addListener: (f) => (handlers.created = f) }, cancel: (id, cb) => { calls.cancel.push(id); cb && cb(); }, erase: (q, cb) => { calls.erase.push(q.id); cb && cb(); } },
    cookies: { getAll: async ({ url }) => [{ name: "sid", value: "abc123" }, { name: "pref", value: "x" }] },
    contextMenus: {
      removeAll: (cb) => setTimeout(() => { activeMenus.clear(); menuState.lastErr = null; cb && cb(); }, 10),
      create: (o, cb) => setTimeout(() => {
        if (activeMenus.has(o.id)) {
          menuState.dupErrors++;
          menuState.lastErr = { message: "Cannot create item with duplicate id " + o.id };
          menuState.pendingRead = true;
        } else {
          activeMenus.add(o.id);
          menuState.lastErr = null;
        }
        cb && cb();
        if (menuState.pendingRead) menuState.uncheckedErrors++;
        menuState.lastErr = null;
        menuState.pendingRead = false;
      }, 5),
      onClicked: { addListener: (f) => (handlers.menu = f) },
    },
    action: { setBadgeText: ({ text }) => calls.badge.push(text), setBadgeBackgroundColor() {} },
    scripting: { executeScript: async () => [{ result: [O + "/small/a1.bin", O + "/small/a2.bin", "javascript:void(0)"] }] },
  };
  const realFetch = fetch;
  const extFetch = (u, o = {}) => realFetch(u, { ...o, headers: { ...(o.headers || {}), Origin: EXT_ORIGIN } });   // what Chrome adds for an extension page
  const sandbox = { chrome, fetch: extFetch, console, setTimeout, clearTimeout, setInterval, clearInterval, AbortController, URL, URLSearchParams,
    navigator: { userAgent: "Mozilla/5.0 (Macintosh) Chrome/158.0 Safari/537.36" }, Date, Promise, JSON, Math, encodeURIComponent };
  const ctx = vm.createContext(sandbox);
  for (const f of ["common.js", "background.js"]) vm.runInContext(fs.readFileSync(path.join(EXT, f), "utf8"), ctx, { filename: f });
  const run = (code) => vm.runInContext(code, ctx);

  // ---- 1. discovery + status before pairing
  let s = await new Promise((r) => chrome.runtime.sendMessage({ type: "status" }, r));
  check("finds the running app by scanning ports", s.state === "unpaired", s);

  // ---- 2. pairing through the real popup.js with a fake DOM
  const els = {}; const el = (id) => (els[id] ||= { id, hidden: false, textContent: "", className: "", checked: false });
  const popCtx = vm.createContext({ ...sandbox, document: { getElementById: el } });
  vm.runInContext(fs.readFileSync(path.join(EXT, "common.js"), "utf8"), popCtx);
  vm.runInContext(fs.readFileSync(path.join(EXT, "popup.js"), "utf8"), popCtx);
  await sleep(500);
  check("popup offers 'Connect to app' when unpaired", els.connect.hidden === false && /Not connected/.test(els.status.textContent), els.status);
  await els.connect.onclick(); await sleep(700);
  let st = await ui("/api/state");
  check("popup shows the same 4-digit code as the app's prompt", st.pairRequests.length === 1 && els.code.textContent === st.pairRequests[0].code && /^\d{4}$/.test(els.code.textContent), [els.code.textContent, st.pairRequests]);
  check("pairing request carries the extension origin", st.pairRequests[0].origin === EXT_ORIGIN, st.pairRequests[0]);
  await ui("/api/pair/resolve", { id: st.pairRequests[0].id, allow: true });
  await sleep(2200);
  check("popup stores a token after approval and says Connected", !!mem.token && /Connected/.test(els.status.textContent), [mem.token, els.status.textContent]);

  // ---- 3. capture a browser download
  await handlers.created({ id: 7, url: O + "/range/viaext.bin?d=5", referrer: "https://site.example/page", fileSize: 6291456, filename: "" });
  let d, end = Date.now() + 25000;
  while (Date.now() < end) { d = (await ui("/api/state")).downloads.find((x) => x.name === "viaext.bin"); if (d && ["Completed", "Error"].includes(d.status)) break; await sleep(300); }
  check("captured download completes in the app", d && d.status === "Completed", d);
  const sha = crypto.createHash("sha256").update(fs.readFileSync(tmp + "/dl/viaext.bin")).digest("hex");
  const want = cp.execSync(`python3 -c "import random,hashlib;print(hashlib.sha256(random.Random(42).randbytes(6*1024*1024)).hexdigest())"`).toString().trim();
  check("content is byte-exact", sha === want, [sha, want]);
  check("browser's own copy cancelled + erased only after the app accepted it", calls.cancel.includes(7) && calls.erase.includes(7), calls);
  check("badge feedback", calls.badge.includes("+1"), calls.badge);
  helper.stdin.write("log\n"); const log = JSON.parse(await waitLine("LOG"));
  const mine = log.filter((l) => l[0].startsWith("/range/viaext.bin"));
  check("cookies, referrer and browser UA forwarded to the origin", mine.length && mine.every((l) => l[1] === "sid=abc123; pref=x" && l[2] === "https://site.example/page" && /Chrome\/158/.test(l[3])), mine[0]);

  // ---- 4. filters
  const nCreated = async (item) => { const before = calls.cancel.length; await handlers.created({ id: Math.floor(Math.random() * 1e6), referrer: "", fileSize: 0, ...item }); await sleep(600); return calls.cancel.length > before; };
  await new Promise((r) => chrome.storage.local.set({ excludedHosts: ["127.0.0.1"] }, r));
  check("excluded site is left to the browser", (await nCreated({ url: O + "/small/ex.bin" })) === false);
  await new Promise((r) => chrome.storage.local.set({ excludedHosts: [], minSizeMB: 10 }, r));
  check("files under the minimum size are left to the browser", (await nCreated({ url: O + "/small/min.bin", fileSize: 300000 })) === false);
  await new Promise((r) => chrome.storage.local.set({ minSizeMB: 0, typeMode: "only", types: ["zip"] }, r));
  check("type filter: .bin not in list is left to the browser", (await nCreated({ url: O + "/small/t.bin" })) === false);
  check("type filter: .zip in list is captured", (await nCreated({ url: O + "/small/t.zip" })) === true);
  await new Promise((r) => chrome.storage.local.set({ typeMode: "all" }, r));
  for (const u of ["blob:https://x/abc", "data:text/plain,hi", "file:///tmp/a.zip"]) check("never captures " + u.split(":")[0] + ": URLs", (await nCreated({ url: u })) === false);
  await new Promise((r) => chrome.storage.local.set({ enabled: false }, r));
  check("master switch off => browser handles everything", (await nCreated({ url: O + "/small/off.bin" })) === false);
  await new Promise((r) => chrome.storage.local.set({ enabled: true }, r));

  // ---- 5. context menus (including concurrent onInstalled + onStartup reload)
  for (const f of [...handlers.installed, ...handlers.startup, ...handlers.installed]) f();
  await sleep(150);
  check("context menus: concurrent init/reload creates cdm-link + cdm-selection without duplicate errors",
    menuState.dupErrors === 0 && menuState.uncheckedErrors === 0 && activeMenus.has("cdm-link") && activeMenus.has("cdm-selection"),
    { dupErrors: menuState.dupErrors, uncheckedErrors: menuState.uncheckedErrors, menus: [...activeMenus] });
  const before = (await ui("/api/state")).downloads.length;
  await handlers.menu({ menuItemId: "cdm-link", linkUrl: O + "/small/ctx.bin", pageUrl: "https://site.example/" }, { id: 1, url: "https://site.example/" });
  await handlers.menu({ menuItemId: "cdm-selection", pageUrl: "https://site.example/" }, { id: 1, url: "https://site.example/" });
  await sleep(1500);
  const names = (await ui("/api/state")).downloads.map((x) => x.name);
  check("context menu: link + selected links (javascript: filtered out)", ["ctx.bin", "a1.bin", "a2.bin"].every((n) => names.includes(n)) && (await ui("/api/state")).downloads.length >= before + 3, names);

  // ---- 6. revoked token -> extension drops it and leaves downloads to the browser
  const pid = (await ui("/api/state")).paired[0].id; await ui("/api/pair/revoke", { id: pid });
  check("after 'Disconnect' in the app, browser keeps its downloads", (await nCreated({ url: O + "/small/rev.bin" })) === false && !mem.token, mem.token);

  // ---- 7. app closed -> nothing is cancelled
  helper.stdin.write("kill\n"); await waitLine("KILLED"); await sleep(300);
  mem.token = "cdm_stale"; mem.port = Number(SP);
  check("app not running => browser keeps the download (nothing cancelled)", (await nCreated({ url: O + "/small/closed.bin" })) === false);

  for (const r of results) console.log(...r);
  helper.stdin.end(); helper.kill(); fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(results.some((r) => r[0] === "FAIL") ? 1 : 0);
})().catch((e) => { console.error("HARNESS ERROR", e); for (const r of results) console.log(...r); process.exit(2); });
