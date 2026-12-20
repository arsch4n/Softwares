const $ = (id) => document.getElementById(id);
let polling = null;

async function render() {
  const c = await getCfg();
  $("enabled").checked = !!c.enabled;
  const s = await new Promise((r) => X.runtime.sendMessage({ type: "status" }, r));
  const st = $("status");
  $("connect").hidden = true; $("disconnect").hidden = true;
  if (!s || s.state === "offline") { st.textContent = "Crimson app is not running. Downloads stay in the browser."; st.className = "status bad"; }
  else if (s.state === "unpaired") { st.textContent = "Not connected yet."; st.className = "status warn"; $("connect").hidden = false; }
  else { st.textContent = "Connected" + (s.info && s.info.active ? " - " + s.info.active + " active" : ""); st.className = "status ok"; $("disconnect").hidden = false; }
  const pend = (await store.get("pair")).pair;
  if (pend) { $("pair").hidden = false; $("code").textContent = pend.code; startPolling(pend); } else $("pair").hidden = true;
}

async function connect() {
  const port = await findApp();
  if (!port) return render();
  const r = await fetch("http://127.0.0.1:" + port + "/api/pair/request", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: "Browser extension" }),
  });
  if (!r.ok) { $("status").textContent = "The app refused the request (too many pending requests?)."; return; }
  const j = await r.json();
  await store.set({ pair: { id: j.id, code: j.code, port, t: Date.now() } });
  render();
}
function startPolling(p) {
  if (polling) return;
  polling = setInterval(async () => {
    if (Date.now() - p.t > 290000) { clearInterval(polling); polling = null; await store.remove("pair"); return render(); }
    try {
      const r = await fetch("http://127.0.0.1:" + p.port + "/api/pair/status?id=" + encodeURIComponent(p.id));
      const j = await r.json();
      if (j.status === "approved" && j.token) { clearInterval(polling); polling = null; await store.set({ token: j.token, port: p.port }); await store.remove("pair"); render(); }
      else if (j.status === "denied" || j.status === "unknown") { clearInterval(polling); polling = null; await store.remove("pair"); render(); }
    } catch (e) {}
  }, 1000);
}
$("connect").onclick = connect;
$("disconnect").onclick = async () => { await store.remove("token"); render(); };
$("enabled").onchange = (e) => store.set({ enabled: e.target.checked });
$("opts").onclick = () => X.runtime.openOptionsPage();
render();
