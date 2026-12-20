/* UI source. Compiled to web/app.js by build_ui.sh. */
const { useState, useEffect, useRef, useMemo, useCallback } = React;
const TOKEN = (document.querySelector('meta[name="cdm-token"]') || {}).content || "";

async function api(path, body) {
  const r = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-CDM-Token": TOKEN, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "HTTP " + r.status);
  return r.json();
}

/* helpers */
const fmtBytes = (n) => {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return (i === 0 ? v.toFixed(0) : v.toFixed(v >= 100 ? 0 : v >= 10 ? 1 : 2)) + " " + u[i];
};
const fmtSpeed = (n) => (n > 0 ? fmtBytes(n) + "/s" : "-");
const fmtEta = (s) => {
  if (!s) return "-";
  if (s < 60) return s + "s";
  if (s < 3600) return Math.floor(s / 60) + "m " + (s % 60) + "s";
  if (s < 86400) return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
  return Math.floor(s / 86400) + "d";
};
const fmtDate = (t) => {
  const d = new Date(t * 1000), n = new Date();
  if (d.toDateString() === n.toDateString()) return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleDateString([], { month: "short", day: "numeric" });
};
const extOf = (name) => { const m = /\.([A-Za-z0-9]{1,5})$/.exec(name || ""); return m ? m[1].toLowerCase() : ""; };
const CATS = [
  [["zip", "7z", "rar", "gz", "tgz", "bz2", "xz", "tar"], "#8e5bd9"],
  [["mp4", "mkv", "mov", "avi", "webm", "m4v"], "#e0572f"],
  [["mp3", "flac", "wav", "m4a", "aac", "ogg"], "#d6479e"],
  [["jpg", "jpeg", "png", "gif", "webp", "heic", "svg"], "#2f9e6f"],
  [["pdf", "doc", "docx", "txt", "epub", "xls", "xlsx", "ppt", "pptx"], "#2f7fd6"],
  [["dmg", "pkg", "iso", "exe", "app", "apk", "deb"], "#4d5b73"],
];
const catColor = (ext) => { for (const [l, c] of CATS) if (l.includes(ext)) return c; return "#6b7385"; };

const URL_RE = /^https?:\/\/[^\s]+$/i;
function expandPattern(url) {          // http://x/img[001-100].jpg  ->  100 links (max 500)
  const m = /\[(\d+)-(\d+)\]/.exec(url);
  if (!m) return [url];
  const a = parseInt(m[1], 10), b = parseInt(m[2], 10), w = m[1].length > 1 && m[1][0] === "0" ? m[1].length : 0;
  if (b < a || b - a > 499) return [url];
  const out = [];
  for (let i = a; i <= b; i++) out.push(url.replace(m[0], w ? String(i).padStart(w, "0") : String(i)));
  return out;
}
function parseLinks(text) {
  const links = [], bad = [];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    if (URL_RE.test(line)) links.push(...expandPattern(line)); else bad.push(line);
  }
  return { links: Array.from(new Set(links)), bad };
}

/* icons */
const P = {
  plus: "M12 5v14M5 12h14", pause: "M8 5v14M16 5v14", trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13",
  folder: "M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2z",
  search: "M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-4.3-4.3", x: "M6 6l12 12M18 6L6 18", check: "M5 12l5 5L20 7",
  refresh: "M20 11a8 8 0 10-2.3 5.7M20 4v7h-7", copy: "M9 9h10v10H9zM5 15V5h10", list: "M4 6h16M4 12h16M4 18h10",
  globe: "M12 3a9 9 0 100 18 9 9 0 000-18zM3 12h18M12 3c2.5 2.5 3.5 5.5 3.5 9s-1 6.5-3.5 9c-2.5-2.5-3.5-5.5-3.5-9s1-6.5 3.5-9z",
  open: "M14 4h6v6M20 4l-9 9M18 14v5H5V6h5", down: "M12 4v12m0 0l-4-4m4 4l4-4M5 20h14", up: "M6 15l6-6 6 6", dn: "M6 9l6 6 6-6",
  sliders: "M4 7h9M17 7h3M4 17h3M11 17h9", help: "M9.5 9a2.5 2.5 0 114 2c-.9.6-1.5 1.1-1.5 2.2M12 17h.01", clock: "M12 3a9 9 0 100 18 9 9 0 000-18zM12 7v5l3 2",
};
const Icon = ({ n, fill, children }) => (
  <svg className={"i" + (fill ? " fill" : "")} viewBox="0 0 24 24" aria-hidden="true">
    {children || <path d={P[n]} />}
  </svg>
);
const Play = () => <Icon fill><path d="M7 4.5l12 7.5-12 7.5z" /></Icon>;

/* small components */
function Modal({ title, onClose, children, footer, wide, top }) {
  useEffect(() => {
    const k = (e) => { if (e.key === "Escape") { e.stopPropagation(); onClose && onClose(); } };
    window.addEventListener("keydown", k, true);
    return () => window.removeEventListener("keydown", k, true);
  }, [onClose]);
  return (
    <div className={"scrim" + (top ? " top" : "")} onMouseDown={(e) => { if (e.target === e.currentTarget && onClose) onClose(); }}>
      <div className={"modal" + (wide ? " wide" : "")} role="dialog" aria-modal="true" aria-label={title}>
        <header><span>{title}</span>{onClose && <button className="btn icon ghost" aria-label="Close" onClick={onClose}><Icon n="x" /></button>}</header>
        <div className="body">{children}</div>
        {footer && <footer>{footer}</footer>}
      </div>
    </div>
  );
}

function FolderField({ value, onChange }) {
  const pick = async () => { try { const r = await api("/api/select-folder", {}); if (r.success) onChange(r.path); } catch (e) {} };
  return (
    <div className="inline">
      <input className="grow inp" type="text" value={value} onChange={(e) => onChange(e.target.value)} spellCheck="false" />
      <button className="btn" onClick={pick}><Icon n="folder" />Choose...</button>
    </div>
  );
}

function FileBadge({ name }) {
  const e = extOf(name);
  return <div className="ftype" style={{ background: catColor(e) }}>{(e || "file").slice(0, 4).toUpperCase()}</div>;
}

/* Add dialog (single, many links, or patterns) */
function AddModal({ init, st, onClose, toast, refresh }) {
  const [text, setText] = useState(init.text || "");
  const [folder, setFolder] = useState(st.settings.downloadDir);
  const [queueId, setQueueId] = useState("main");
  const [nq, setNq] = useState({ name: "", max: 2, sched: false, start: "02:00", stop: "07:00", days: [0, 1, 2, 3, 4, 5, 6] });
  const [fname, setFname] = useState("");
  const [advanced, setAdvanced] = useState(false);
  const [referer, setReferer] = useState("");
  const ta = useRef(null);
  useEffect(() => { if (ta.current) ta.current.focus(); }, []);
  const { links, bad } = useMemo(() => parseLinks(text), [text]);
  const submit = async (start) => {
    if (!links.length) return;
    const items = links.map((url) => {
      const it = { url };
      if (links.length === 1 && fname.trim()) it.filename = fname.trim();
      if (referer.trim()) it.referer = referer.trim();
      return it;
    });
    try {
      let qid = queueId;
      if (queueId === "__new__") {            // create the queue first, then put the downloads in it
        const created = await api("/api/queues", {
          name: nq.name.trim() || "New queue", maxConcurrent: nq.max,
          schedule: nq.sched ? { enabled: true, start: nq.start, stop: nq.stop, days: nq.days } : undefined,
        });
        qid = created.id;
      }
      const r = await api("/api/downloads", { items, saveDir: folder, queueId: qid, start });
      toast((r.ids.length === 1 ? "Added 1 download" : "Added " + r.ids.length + " downloads") + (start === "now" ? "" : " to the queue"));
      refresh(); onClose();
    } catch (e) { toast("Could not add: " + e.message, "err"); }
  };
  return (
    <Modal title="Add downloads" onClose={onClose} footer={<>
      <button className="btn" onClick={onClose}>Cancel</button>
      <button className="btn" disabled={!links.length} onClick={() => submit("later")}>Download later</button>
      <button className="btn primary" disabled={!links.length} onClick={() => submit("now")}><Icon n="down" />Start{links.length > 1 ? " " + links.length : ""}</button>
    </>}>
      <div className="field">
        <label htmlFor="urls">Links <span className="hint">(one per line - ranges like img[001-050].jpg are expanded)</span></label>
        <textarea id="urls" ref={ta} value={text} onChange={(e) => setText(e.target.value)} spellCheck="false"
          placeholder={"https://example.com/file.zip"} style={{ minHeight: init.batch ? 150 : 84 }}
          onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter") submit("now"); }} />
        {text.trim() && (
          <div className={"hint " + (links.length && !bad.length ? "ok" : bad.length ? "err" : "")}>
            {links.length} link{links.length === 1 ? "" : "s"} ready{bad.length ? " - " + bad.length + " line" + (bad.length > 1 ? "s" : "") + " ignored (not http/https)" : ""}
          </div>
        )}
      </div>
      <div className="field"><label>Save to</label><FolderField value={folder} onChange={setFolder} /></div>
      <div className="inline">
        <div className="field grow"><label>Queue</label>
          <select value={queueId} onChange={(e) => setQueueId(e.target.value)} aria-label="Queue">
            {st.queues.map((q) => <option key={q.id} value={q.id}>{q.name}</option>)}
            <option value="__new__">+ Create new queue...</option>
          </select>
        </div>
        {links.length === 1 && <div className="field grow"><label>Save as (optional)</label><input type="text" value={fname} onChange={(e) => setFname(e.target.value)} placeholder="keep server name" /></div>}
      </div>
      {queueId === "__new__" && (
        <div className="card" aria-label="New queue">
          <div className="inline">
            <div className="field grow"><label>Queue name</label>
              <input type="text" value={nq.name} placeholder="e.g. Overnight" onChange={(e) => setNq({ ...nq, name: e.target.value })} /></div>
            <div className="field"><label>Max parallel</label>
              <input type="number" min="1" max="16" style={{ width: 80 }} value={nq.max} onChange={(e) => setNq({ ...nq, max: Math.max(1, Math.min(16, parseInt(e.target.value || "1", 10))) })} /></div>
          </div>
          <label className="switch"><input type="checkbox" checked={nq.sched} onChange={(e) => setNq({ ...nq, sched: e.target.checked })} />Start and stop this queue on a schedule</label>
          {nq.sched && (
            <div className="row2" style={{ alignItems: "flex-end" }}>
              <TimeField label="Start at" value={nq.start} onChange={(v) => setNq({ ...nq, start: v })} />
              <TimeField label="Stop at" value={nq.stop} onChange={(v) => setNq({ ...nq, stop: v })} />
              <div className="field"><label>Days</label>
                <div className="chips">{DAYS.map((d, i) => {
                  const on = nq.days.includes(i);
                  return <button key={i} type="button" className={"chip" + (on ? " on" : "")} aria-pressed={on}
                    onClick={() => setNq({ ...nq, days: on ? nq.days.filter((n) => n !== i) : [...nq.days, i].sort() })}>{d}</button>;
                })}</div></div>
            </div>
          )}
          <div className="hint">{nq.sched ? "The queue runs by itself during that time (the app must be open and the Mac awake)." : "Downloads wait in this queue until you start it from Queues."}</div>
        </div>
      )}
      <button className="btn ghost sm" style={{ justifySelf: "start" }} onClick={() => setAdvanced(!advanced)}><Icon n={advanced ? "up" : "dn"} />Advanced</button>
      {advanced && <div className="field"><label>Referer (for sites that check where you came from)</label><input type="text" value={referer} onChange={(e) => setReferer(e.target.value)} placeholder="https://example.com/page" /></div>}
    </Modal>
  );
}

/* Queues & schedule */
const DAYS = ["M", "T", "W", "T", "F", "S", "S"];
function TimeField({ label, value, onChange }) {
  return (
    <div className="field"><label>{label}</label>
      <div className="inline"><input type="time" value={value || ""} onChange={(e) => onChange(e.target.value)} />
        {value ? <button className="btn icon ghost sm" aria-label={"Clear " + label} onClick={() => onChange("")}><Icon n="x" /></button> : null}</div>
    </div>
  );
}
function QueueCard({ q, counts, save, del, toggle }) {
  const [name, setName] = useState(q.name);
  useEffect(() => setName(q.name), [q.name]);
  const s = q.schedule;
  const setS = (patch) => save({ id: q.id, schedule: patch });
  const summary = !s.enabled ? "No schedule" : s.start && s.stop ? "Runs " + s.start + " - " + s.stop : s.start ? "Starts at " + s.start : s.stop ? "Stops at " + s.stop : "Set a start and/or stop time";
  return (
    <div className="card">
      <div className="row2">
        <input className="inp" style={{ width: 170, fontWeight: 600 }} value={name} onChange={(e) => setName(e.target.value)}
          onBlur={() => name.trim() && name !== q.name && save({ id: q.id, name })} aria-label="Queue name" />
        <span className={"badge" + (q.active ? " Downloading" : "")}>{q.active ? "Running" : "Idle"}</span>
        <span className="hint">{counts.queued} waiting - {counts.running} downloading</span>
        <span className="spacer" style={{ flex: 1 }} />
        <button className="btn sm" onClick={() => toggle(q)}>{q.active ? <><Icon n="pause" />Stop</> : <><Play />Start</>}</button>
        {q.id !== "main" && <button className="btn sm danger" onClick={() => del(q)}><Icon n="trash" />Delete</button>}
      </div>
      <div className="row2">
        <label className="switch"><span className="lbl">Max parallel</span>
          <input className="inp" type="number" min="1" max="16" style={{ width: 64 }} defaultValue={q.maxConcurrent}
            onBlur={(e) => save({ id: q.id, maxConcurrent: parseInt(e.target.value || "1", 10) })} /></label>
        <label className="switch"><input type="checkbox" checked={!!s.enabled} onChange={(e) => setS({ enabled: e.target.checked })} /><span className="lbl">Use schedule</span></label>
        <span className="hint">{summary}</span>
      </div>
      {s.enabled && (
        <div className="row2" style={{ alignItems: "flex-end" }}>
          <TimeField label="Start at" value={s.start} onChange={(v) => setS({ start: v })} />
          <TimeField label="Stop at" value={s.stop} onChange={(v) => setS({ stop: v })} />
          <div className="field"><label>Days</label>
            <div className="chips">{DAYS.map((d, i) => {
              const on = (s.days || []).includes(i);
              return <button key={i} className={"chip" + (on ? " on" : "")} aria-pressed={on}
                onClick={() => setS({ days: on ? s.days.filter((x) => x !== i) : [...s.days, i] })}>{d}</button>;
            })}</div></div>
        </div>
      )}
    </div>
  );
}
function QueuesModal({ st, onClose, refresh, toast, ask }) {
  const save = async (b) => { try { await api("/api/queues", b); refresh(); } catch (e) { toast(e.message, "err"); } };
  const counts = (id) => ({
    queued: st.downloads.filter((d) => d.queueId === id && d.status === "Queued").length,
    running: st.downloads.filter((d) => d.queueId === id && d.status === "Downloading").length,
  });
  return (
    <Modal title="Queues & schedule" wide onClose={onClose} footer={<>
      <button className="btn" onClick={() => save({ name: "New queue" })}><Icon n="plus" />New queue</button>
      <button className="btn primary" onClick={onClose}>Done</button>
    </>}>
      <div className="hint">A queue downloads its waiting items a few at a time and starts the next one when one finishes. A schedule starts (and optionally stops) it by itself - even when the window is hidden. The Mac must be awake and the app open.</div>
      {st.queues.map((q) => (
        <QueueCard key={q.id} q={q} counts={counts(q.id)} save={save}
          toggle={async (x) => { await api("/api/queues/active", { id: x.id, active: !x.active }); refresh(); }}
          del={(x) => ask({ title: "Delete queue \"" + x.name + "\"?", body: "Its downloads are not deleted; they move to Main.", label: "Delete queue", danger: true,
            run: async () => { await api("/api/queues/delete", { id: x.id }); refresh(); } })} />
      ))}
    </Modal>
  );
}

/* Settings */
function SettingsModal({ st, onClose, refresh, openBrowser }) {
  const s = st.settings;
  const set = async (patch) => { await api("/api/settings", patch); refresh(); };
  const [limit, setLimit] = useState(String(s.speedLimitKBps));
  return (
    <Modal title="Settings" onClose={onClose} footer={<button className="btn primary" onClick={onClose}>Done</button>}>
      <div className="field"><label>Default download folder</label><FolderField value={s.downloadDir} onChange={(v) => set({ downloadDir: v })} /></div>
      <div className="inline">
        <div className="field grow"><label>Connections per download: <b>{s.connections}</b></label>
          <input type="range" min="1" max="16" value={s.connections} onChange={(e) => set({ connections: +e.target.value })} />
          <span className="hint">More connections can be faster; a few servers block more than 2-4.</span></div>
        <div className="field grow"><label>Speed limit (KB/s, 0 = unlimited)</label>
          <input type="number" min="0" value={limit} onChange={(e) => setLimit(e.target.value)} onBlur={() => set({ speedLimitKBps: Math.max(0, parseInt(limit || "0", 10)) })} /></div>
      </div>
      <div className="field"><label>Appearance</label>
        <select value={s.theme || "system"} onChange={(e) => set({ theme: e.target.value })}>
          <option value="system">Match system</option><option value="light">Light</option><option value="dark">Dark</option></select></div>
      <label className="switch"><input type="checkbox" checked={s.notify} onChange={(e) => set({ notify: e.target.checked })} />Show a notification when a download finishes</label>
      <div className="field"><label>When a browser sends a download</label>
        <select value={s.captureMode} onChange={(e) => set({ captureMode: e.target.value })}>
          <option value="auto">Start it immediately</option><option value="ask">Ask me first (file info dialog)</option><option value="off">Ignore (let the browser download)</option></select>
        <button className="btn sm" style={{ justifySelf: "start" }} onClick={openBrowser}><Icon n="globe" />Browser integration...</button></div>
      <label className="switch"><input type="checkbox" checked={s.allowInsecureTLS} onChange={(e) => set({ allowInsecureTLS: e.target.checked })} />Allow invalid HTTPS certificates <span className="hint">(not recommended)</span></label>
      <div className="hint">Crimson Download Manager {st.version}</div>
    </Modal>
  );
}

/* Browser integration */
function BrowserModal({ st, onClose, refresh, toast }) {
  const revoke = async (id) => { await api("/api/pair/revoke", { id }); refresh(); };
  return (
    <Modal title="Browser integration" wide onClose={onClose} footer={<button className="btn primary" onClick={onClose}>Done</button>}>
      <div className="hint">The extension sends downloads that your browser starts to this app, so they get segmented, resumable downloads. If the app is not running, the browser downloads as usual.</div>
      <div className="card">
        <div className="lbl">Install the extension (Chrome, Edge, Brave, Arc, Opera)</div>
        <ol className="steps">
          <li>Open <span className="kbd">chrome://extensions</span> and switch on <b>Developer mode</b>.</li>
          <li>Click <b>Load unpacked</b> and choose the folder below.</li>
          <li>Click the Crimson icon in the toolbar, then <b>Connect to app</b>. Approve the request here when it appears.</li>
        </ol>
        <div className="inline"><div className="codebox grow">{st.extensionPath || "extension/"}</div>
          <button className="btn" onClick={async () => { try { await api("/api/reveal-extension", {}); } catch (e) { toast("Could not open the folder", "err"); } }}><Icon n="folder" />Show in Finder</button></div>
        <div className="hint">Firefox: use <span className="kbd">about:debugging</span> - This Firefox - Load Temporary Add-on - pick <span className="kbd">manifest.firefox.json</span>.</div>
      </div>
      <div className="card">
        <div className="lbl">Connected browsers</div>
        {st.paired.length === 0 && <div className="hint">None yet.</div>}
        {st.paired.map((p) => (
          <div key={p.id} className="inline"><Icon n="globe" /><div className="grow"><b>{p.name}</b>
            <div className="hint">Paired {fmtDate(p.created)}{p.lastSeen ? " - last used " + fmtDate(p.lastSeen) : ""}</div></div>
            <button className="btn sm danger" onClick={() => revoke(p.id)}>Disconnect</button></div>
        ))}
      </div>
    </Modal>
  );
}
function PairPrompt({ req, refresh }) {
  const answer = async (allow) => { await api("/api/pair/resolve", { id: req.id, allow }); refresh(); };
  return (
    <Modal title="Allow a browser to connect?" top onClose={() => answer(false)} footer={<>
      <button className="btn" onClick={() => answer(false)}>Deny</button>
      <button className="btn primary" onClick={() => answer(true)}><Icon n="check" />Allow</button></>}>
      <div><b>{req.name}</b> wants to send downloads to this app.</div>
      <div className="pairbig" aria-label={"Pairing code " + req.code}>{req.code}</div>
      <div className="hint">Only allow if the browser extension is showing this same code. Anything else asking to connect should be denied.</div>
    </Modal>
  );
}
function CaptureModal({ items, st, refresh, toast }) {
  const [vals, setVals] = useState({});
  const p = items[0];
  const v = vals[p.id] || {};
  const set = (patch) => setVals({ ...vals, [p.id]: { ...v, ...patch } });
  const host = (() => { try { return new URL(p.url).host; } catch (e) { return ""; } })();
  const go = async (action) => {
    const edited = !!v.userEditedFilename;
    try {
      await api("/api/capture/resolve", {
        id: p.id, action, saveDir: v.folder || st.settings.downloadDir, queueId: v.queue || "main",
        filename: edited ? v.name : undefined, userEditedFilename: edited,
      });
      refresh();
    } catch (e) { toast(e.message, "err"); }
  };
  return (
    <Modal title={"Download file info" + (items.length > 1 ? " (1 of " + items.length + ")" : "")} top onClose={() => go("cancel")} footer={<>
      <button className="btn" onClick={() => go("cancel")}>Cancel</button>
      <button className="btn" onClick={() => go("later")}>Download later</button>
      <button className="btn primary" onClick={() => go("start")}><Icon n="down" />Start download</button></>}>
      <div className="field"><label>File name</label><input type="text" value={v.userEditedFilename ? v.name : p.name}
        onChange={(e) => set({ name: e.target.value, userEditedFilename: e.target.value.trim().length > 0 })} /></div>
      <div className="field"><label>From</label><div className="codebox">{host}<div className="hint" style={{ wordBreak: "break-all" }}>{p.url}</div></div></div>
      <div className="field"><label>Save to</label><FolderField value={v.folder || st.settings.downloadDir} onChange={(f) => set({ folder: f })} /></div>
      <div className="field"><label>Queue</label><select value={v.queue || "main"} onChange={(e) => set({ queue: e.target.value })}>{st.queues.map((q) => <option key={q.id} value={q.id}>{q.name}</option>)}</select></div>
    </Modal>
  );
}
function HelpModal({ onClose }) {
  const rows = [["Add downloads", "Cmd N"], ["Paste many links", "Cmd B"], ["Search", "Cmd F"], ["Select all", "Cmd A"],
    ["Pause / resume selection", "Space"], ["Open finished file", "Return"], ["Remove from list", "Delete"],
    ["Remove and move file to Trash", "Cmd Delete"], ["Move selection", "Up / Down"]];
  return (
    <Modal title="Help" onClose={onClose} footer={<button className="btn primary" onClick={onClose}>Close</button>}>
      <p style={{ margin: 0 }}><b>Adding downloads:</b> click <b>Add</b> for a single link, or <b>Batch</b> to paste many links at once. You can also paste links with <span className="kbd">Cmd V</span> or drag them onto the window.</p>
      <p style={{ margin: 0 }}><b>Queues & schedule:</b> create queues from the <b>Queues</b> button, or right in the Add window. A queue can start and stop by itself based on your Mac's clock.</p>
      <p style={{ margin: 0 }}><b>Managing files:</b> use the right-click menu or the toolbar to start, pause, resume or remove items. Removing from the list keeps the file.</p>
      <p style={{ margin: 0 }}><b>Browser downloads:</b> install the extension from the globe button to send browser downloads here.</p>
      <div className="lbl">Keyboard shortcuts</div>
      <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: "6px 16px" }}>
        {rows.map(([a, k]) => [<span key={a}>{a}</span>, <span key={a + "k"}><span className="kbd">{k}</span></span>])}
      </div>
    </Modal>
  );
}
function AboutModal({ st, onClose }) {
  return (
    <Modal title="About" onClose={onClose} footer={<button className="btn primary" onClick={onClose}>Close</button>}>
      <div style={{ textAlign: "center", display: "grid", gap: 6, justifyItems: "center" }}>
        <img src="app_icon.png" alt="" style={{ width: 72, height: 72, borderRadius: 16 }} />
        <h2 style={{ margin: "6px 0 0", fontSize: 18 }}>Crimson Download Manager</h2>
        <div className="hint">Version {st.version}</div>
        <div className="hint">Copyright © 2026 Arshan Najafi</div>
        <div style={{ marginTop: 8, display: "grid", gap: 4 }}>
          <a href="https://arshan-najafi.com" style={{ color: "var(--info)" }}>https://arshan-najafi.com</a>
          <a href="https://arshan-najafi.com/links" style={{ color: "var(--info)" }}>https://arshan-najafi.com/links</a>
        </div>
      </div>
    </Modal>
  );
}
function ConfirmModal({ c, onClose }) {
  return (
    <Modal title={c.title} top onClose={onClose} footer={<>
      <button className="btn" onClick={onClose}>Cancel</button>
      <button className={"btn primary"} onClick={async () => { await c.run(); onClose(); }}>{c.label}</button></>}>
      <div>{c.body}</div>
    </Modal>
  );
}

/* context menu */
function Ctx({ x, y, items, onClose }) {
  const ref = useRef(null);
  const [pos, setPos] = useState({ left: x, top: y });
  useEffect(() => {
    const r = ref.current.getBoundingClientRect();
    setPos({ left: Math.min(x, window.innerWidth - r.width - 8), top: Math.min(y, window.innerHeight - r.height - 8) });
    const close = () => onClose();
    const k = (e) => e.key === "Escape" && onClose();
    window.addEventListener("mousedown", close); window.addEventListener("blur", close); window.addEventListener("keydown", k);
    return () => { window.removeEventListener("mousedown", close); window.removeEventListener("blur", close); window.removeEventListener("keydown", k); };
  }, []);
  return (
    <div className="ctx" ref={ref} style={pos} role="menu" onMouseDown={(e) => e.stopPropagation()}>
      {items.map((it, i) => it === "-" ? <hr key={i} /> : it.sub ? <div className="sub" key={i}>{it.sub}</div> :
        <button key={i} role="menuitem" disabled={it.disabled} onClick={() => { onClose(); it.run(); }}>{it.icon && <Icon n={it.icon} />}{it.label}</button>)}
    </div>
  );
}

/* detail panel */
function Detail({ d, onCopy }) {
  const total = d.total || 0;
  return (
    <div className="detail">
      <div className="top"><span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{d.name}</span>
        <span className="hint">{d.connections ? d.connections + " connection" + (d.connections > 1 ? "s" : "") : ""}</span></div>
      {total > 0 && d.segments && d.segments.length > 0 && d.status !== "Completed" && (
        <div className="segmap" aria-label="Download progress per connection">
          {d.segments.map((s, i) => {
            const end = s[1] == null ? total - 1 : s[1], len = end + 1 - s[0];
            const done = Math.max(0, Math.min(len, s[2] - s[0]));
            return <div className="seg" key={i} style={{ left: (s[0] / total) * 100 + "%", width: (len / total) * 100 + "%" }}><i style={{ width: (done / len) * 100 + "%" }} /></div>;
          })}
        </div>
      )}
      <dl>
        <dt>Address</dt><dd title={d.url}>{d.url}</dd>
        <dt>Saved in</dt><dd title={d.path || d.saveDir}>{d.path || d.saveDir}</dd>
        <dt>Resume</dt><dd>{d.resumable ? "Supported" : "Not supported by this server (restarts from the beginning)"}</dd>
        {d.error && <><dt>Problem</dt><dd title={d.error} style={{ color: "var(--err)", whiteSpace: "normal", overflowWrap: "anywhere" }}>{d.error}</dd></>}
      </dl>
    </div>
  );
}

/* main app */
function App() {
  const [st, setSt] = useState(null);
  const [online, setOnline] = useState(true);
  const [sel, setSel] = useState(new Set());
  const [filter, setFilter] = useState({ kind: "all" });
  const [q, setQ] = useState("");
  const [sort, setSort] = useState({ key: "created", dir: -1 });
  const [modal, setModal] = useState(null);
  const [ctx, setCtx] = useState(null);
  const [toasts, setToasts] = useState([]);
  const [dragging, setDragging] = useState(false);
  const [detailOpen, setDetailOpen] = useState(true);
  const detailRef = useRef(null);
  const lastRef = useRef(null);
  const searchRef = useRef(null);
  const busy = useRef(false);
  const again = useRef(false);

  const refresh = useCallback(async () => {
    if (busy.current) { again.current = true; return; }      // a poll is in flight: run once more right after it
    busy.current = true;
    try { setSt(await api("/api/state" + (detailRef.current ? "?detail=" + detailRef.current : ""))); setOnline(true); }
    catch (e) { setOnline(false); }
    finally {
      busy.current = false;
      if (again.current) { again.current = false; refresh(); }
    }
  }, []);
  useEffect(() => { refresh(); const t = setInterval(refresh, 700); return () => clearInterval(t); }, [refresh]);

  const toast = useCallback((msg, kind) => {
    const id = Math.random();
    setToasts((t) => [...t, { id, msg, kind }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 3200);
  }, []);

  /* theme comes from the engine settings so it survives restarts */
  useEffect(() => {
    if (!st) return;
    const th = st.settings.theme;
    if (th === "light" || th === "dark") document.documentElement.setAttribute("data-theme", th); else document.documentElement.removeAttribute("data-theme");
  }, [st && st.settings.theme]);

  const downloads = st ? st.downloads : [];
  const rows = useMemo(() => {
    let r = downloads;
    if (filter.kind === "status") r = r.filter((d) => d.status === filter.v);
    if (filter.kind === "queue") r = r.filter((d) => d.queueId === filter.v);
    if (q.trim()) { const s = q.trim().toLowerCase(); r = r.filter((d) => d.name.toLowerCase().includes(s) || d.url.toLowerCase().includes(s)); }
    const k = sort.key;
    return [...r].sort((a, b) => {
      const x = a[k], y = b[k];
      const c = typeof x === "string" ? x.localeCompare(y) : (x || 0) - (y || 0);
      return c * sort.dir || (b.created - a.created);
    });
  }, [downloads, filter, q, sort]);
  const byId = useMemo(() => Object.fromEntries(downloads.map((d) => [d.id, d])), [downloads]);
  const selected = useMemo(() => [...sel].map((id) => byId[id]).filter(Boolean), [sel, byId]);
  const one = selected.length === 1 ? selected[0] : null;
  detailRef.current = one && detailOpen ? one.id : null;

  const act = useCallback(async (action, ids, extra) => {
    try { await api("/api/action", { action, ids, ...(extra || {}) }); } catch (e) { toast(e.message, "err"); }
    refresh();
  }, [refresh, toast]);
  const ask = useCallback((c) => setModal({ type: "confirm", c }), []);
  const removeIds = (ids, del) => {
    const ds = ids.map((i) => byId[i]).filter(Boolean);
    const partial = ds.some((d) => d.status !== "Completed" && d.downloaded > 0);
    if (del || partial) {
      ask({ title: del ? "Move " + ds.length + " file" + (ds.length > 1 ? "s" : "") + " to the Trash?" : "Remove " + ds.length + " download" + (ds.length > 1 ? "s" : "") + "?",
        body: del ? "The downloads are removed from the list and completed files are moved to the Trash." : "Partly downloaded data will be discarded.",
        label: del ? "Move to Trash" : "Remove", run: () => act("remove", ids, { deleteFile: !!del }) });
    } else act("remove", ids);
    setSel(new Set());
  };

  /* open dialogs from native menu / keyboard / paste / drop */
  const openAdd = useCallback((text, batch) => setModal({ type: "add", init: { text: text || "", batch: !!batch } }), []);
  useEffect(() => {
    window.cdm = { openAdd: () => openAdd(""), openBatch: () => openAdd("", true), openSettings: () => setModal({ type: "settings" }),
      openBrowser: () => setModal({ type: "browser" }), openQueues: () => setModal({ type: "queues" }),
      openHelp: () => setModal({ type: "help" }), openAbout: () => setModal({ type: "about" }) };
  }, [openAdd]);

  const S = useRef({}); S.current = { rows, sel, selected, modal, ctx, act, removeIds, one };
  useEffect(() => {
    const onKey = (e) => {
      const t = e.target, typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT");
      const { rows, sel, selected, modal, act, removeIds, one } = S.current;
      const mod = e.metaKey || e.ctrlKey;
      if (modal) return;
      if (mod && e.key === "n") { e.preventDefault(); openAdd(""); return; }
      if (mod && e.key === "b") { e.preventDefault(); openAdd("", true); return; }
      if (mod && e.key === "f") { e.preventDefault(); searchRef.current && searchRef.current.focus(); return; }
      if (typing) return;
      if (mod && e.key === "a") { e.preventDefault(); setSel(new Set(rows.map((d) => d.id))); return; }
      if (e.key === " " && selected.length) {
        e.preventDefault();
        const allRun = selected.every((d) => d.status === "Downloading");
        act(allRun ? "pause" : "resume", selected.map((d) => d.id));
      } else if (e.key === "Enter" && one && one.status === "Completed") { api("/api/open", { id: one.id }); }
      else if ((e.key === "Delete" || e.key === "Backspace") && selected.length) { e.preventDefault(); removeIds(selected.map((d) => d.id), mod); }
      else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && rows.length) {
        e.preventDefault();
        const cur = lastRef.current ? rows.findIndex((d) => d.id === lastRef.current) : -1;
        const nx = Math.max(0, Math.min(rows.length - 1, cur + (e.key === "ArrowDown" ? 1 : -1)));
        lastRef.current = rows[nx].id;
        setSel(new Set([rows[nx].id]));
      } else if (e.key === "Escape") setSel(new Set());
    };
    const onPaste = (e) => {
      const t = e.target;
      if (S.current.modal || (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA"))) return;
      const text = (e.clipboardData && e.clipboardData.getData("text")) || "";
      if (parseLinks(text).links.length) { e.preventDefault(); openAdd(text, text.includes("\n")); }
    };
    let depth = 0;
    const onEnter = (e) => { if (e.dataTransfer && [...e.dataTransfer.types].some((x) => x === "text/uri-list" || x === "text/plain")) { depth++; setDragging(true); } };
    const onLeave = () => { depth = Math.max(0, depth - 1); if (!depth) setDragging(false); };
    const onOver = (e) => e.preventDefault();
    const onDrop = (e) => {
      e.preventDefault(); depth = 0; setDragging(false);
      const text = e.dataTransfer.getData("text/uri-list") || e.dataTransfer.getData("text/plain");
      if (text && parseLinks(text).links.length) openAdd(text, text.trim().includes("\n")); else toast("No http(s) links found in what was dropped", "err");
    };
    window.addEventListener("keydown", onKey); window.addEventListener("paste", onPaste);
    window.addEventListener("dragenter", onEnter); window.addEventListener("dragleave", onLeave);
    window.addEventListener("dragover", onOver); window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("keydown", onKey); window.removeEventListener("paste", onPaste);
      window.removeEventListener("dragenter", onEnter); window.removeEventListener("dragleave", onLeave);
      window.removeEventListener("dragover", onOver); window.removeEventListener("drop", onDrop);
    };
  }, [openAdd, toast]);

  if (!st) return <div className="empty"><div>{online ? "Starting engine..." : "Cannot reach the download engine. Retrying..."}</div></div>;

  const counts = { all: downloads.length };
  for (const s of ["Downloading", "Queued", "Paused", "Completed", "Error"]) counts[s] = downloads.filter((d) => d.status === s).length;
  const qCount = (id) => downloads.filter((d) => d.queueId === id).length;
  const canResume = selected.some((d) => ["Paused", "Error", "Queued"].includes(d.status));
  const canPause = selected.some((d) => ["Downloading", "Queued"].includes(d.status));
  const sortBy = (key) => setSort((s) => (s.key === key ? { key, dir: -s.dir } : { key, dir: key === "name" ? 1 : -1 }));
  const Head = ({ k, label, cls }) => (
    <div className={"h " + (cls || "")} role="columnheader" onClick={() => sortBy(k)} aria-sort={sort.key === k ? (sort.dir > 0 ? "ascending" : "descending") : "none"}>
      {label}{sort.key === k && <Icon n={sort.dir > 0 ? "up" : "dn"} />}</div>
  );
  const onRowClick = (e, d) => {
    if (e.metaKey || e.ctrlKey) setSel((s) => { const n = new Set(s); n.has(d.id) ? n.delete(d.id) : n.add(d.id); return n; });
    else if (e.shiftKey && lastRef.current) {
      const a = rows.findIndex((r) => r.id === lastRef.current), b = rows.findIndex((r) => r.id === d.id);
      if (a >= 0 && b >= 0) setSel(new Set(rows.slice(Math.min(a, b), Math.max(a, b) + 1).map((r) => r.id)));
    } else setSel(new Set([d.id]));
    lastRef.current = d.id;
  };
  const onCtx = (e, d) => {
    e.preventDefault();
    const ids = sel.has(d.id) ? [...sel] : [d.id];
    if (!sel.has(d.id)) setSel(new Set([d.id]));
    const ds = ids.map((i) => byId[i]).filter(Boolean);
    const single = ds.length === 1 ? ds[0] : null;
    const items = [
      { label: "Open", icon: "open", disabled: !(single && single.status === "Completed"), run: () => api("/api/open", { id: d.id }).then((r) => !r.ok && toast(r.error, "err")) },
      { label: "Show in Finder", icon: "folder", disabled: !single, run: () => api("/api/reveal", { id: d.id }).then((r) => !r.ok && toast(r.error, "err")) },
      "-",
      { label: ds.some((x) => x.status === "Error") ? "Retry" : "Resume", icon: "refresh", disabled: !ds.some((x) => ["Paused", "Error", "Queued"].includes(x.status)), run: () => act("resume", ids) },
      { label: "Pause", icon: "pause", disabled: !ds.some((x) => ["Downloading", "Queued"].includes(x.status)), run: () => act("pause", ids) },
      { label: "Download again", icon: "down", run: () => act("redownload", ids) },
      "-", { sub: "Move to queue" },
      ...st.queues.map((qq) => ({ label: qq.name, icon: "list", disabled: ds.every((x) => x.queueId === qq.id), run: () => act("move", ids, { queueId: qq.id }) })),
      "-",
      { label: "Copy link", icon: "copy", disabled: !single, run: () => { navigator.clipboard && navigator.clipboard.writeText(d.url); toast("Link copied"); } },
      { label: "Remove from list", icon: "x", run: () => removeIds(ids, false) },
      { label: "Remove and move file to Trash", icon: "trash", run: () => removeIds(ids, true) },
    ];
    setCtx({ x: e.clientX, y: e.clientY, items });
  };
  const sideItem = (label, f, n, note) => {
    const on = f.kind === filter.kind && f.v === filter.v;
    return (
      <button key={label + (f.v || "")} className={"side-item" + (on ? " on" : "")} onClick={() => setFilter(f)} aria-current={on}>
        <span className="lbl2">{label}</span>{note ? <span className="note">{note}</span> : null}<span className="n">{n}</span></button>
    );
  };
  const modalEl = (() => {
    if (!modal) return null;
    const close = () => setModal(null);
    if (modal.type === "add") return <AddModal init={modal.init} st={st} onClose={close} toast={toast} refresh={refresh} />;
    if (modal.type === "queues") return <QueuesModal st={st} onClose={close} refresh={refresh} toast={toast} ask={ask} />;
    if (modal.type === "settings") return <SettingsModal st={st} onClose={close} refresh={refresh} openBrowser={() => setModal({ type: "browser" })} />;
    if (modal.type === "browser") return <BrowserModal st={st} onClose={close} refresh={refresh} toast={toast} />;
    if (modal.type === "help") return <HelpModal onClose={close} />;
    if (modal.type === "about") return <AboutModal st={st} onClose={close} />;
    if (modal.type === "confirm") return <ConfirmModal c={modal.c} onClose={close} />;
    return null;
  })();
  const empty = downloads.length === 0
    ? <><Icon n="down" /><h2>No downloads yet</h2><div>Add a link, paste with <span className="kbd">Cmd V</span>, or drop one here.</div>
        <div className="drop"><button className="btn primary" onClick={() => openAdd("")}><Icon n="plus" />Add download</button></div></>
    : <><h2>Nothing here</h2><div>No downloads match this view{q ? " and search" : ""}.</div></>;

  return (
    <div className="app">
      {!online && <div className="banner" role="alert">Lost connection to the download engine - retrying...</div>}
      <div className="toolbar">
        <div className="brand"><img src="app_icon.png" alt="" /><span>Crimson</span></div>
        <button className="btn primary" onClick={() => openAdd("")}><Icon n="plus" /><span className="t">Add</span></button>
        <button className="btn" onClick={() => openAdd("", true)} title="Paste many links (Cmd B)"><Icon n="list" /><span className="t">Batch</span></button>
        <div className="sep" />
        <button className="btn" disabled={!canResume} onClick={() => act("resume", selected.map((d) => d.id))}><Play /><span className="t">Resume</span></button>
        <button className="btn" disabled={!canPause} onClick={() => act("pause", selected.map((d) => d.id))}><Icon n="pause" /><span className="t">Pause</span></button>
        <button className="btn danger" disabled={!selected.length} onClick={() => removeIds(selected.map((d) => d.id), false)}><Icon n="trash" /><span className="t">Remove</span></button>
        <button className="btn" disabled={!counts.Completed} onClick={() => ask({ title: "Clear finished downloads?", body: "They are removed from the list. The files stay on your Mac.", label: "Clear",
          run: () => act("remove", downloads.filter((d) => d.status === "Completed").map((d) => d.id)) })}><Icon n="check" /><span className="t">Clear finished</span></button>
        <div className="spacer" />
        <div className="search"><Icon n="search" /><input ref={searchRef} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search" aria-label="Search downloads" /></div>
        <button className="btn" onClick={() => setModal({ type: "queues" })}><Icon n="clock" /><span className="t">Queues</span></button>
        <button className="btn icon ghost" aria-label="Browser integration" title="Browser integration" onClick={() => setModal({ type: "browser" })}><Icon n="globe" /></button>
        <button className="btn icon ghost" aria-label="Settings" title="Settings" onClick={() => setModal({ type: "settings" })}><Icon><path d={P.sliders} /><circle cx="15" cy="7" r="2" /><circle cx="9" cy="17" r="2" /></Icon></button>
        <button className="btn" onClick={() => setModal({ type: "help" })} title="Help"><Icon><circle cx="12" cy="12" r="9" /><path d={P.help} /></Icon><span className="t">Help</span></button>
        <button className="btn" onClick={() => setModal({ type: "about" })} title="About"><Icon><circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 8h.01" /></Icon><span className="t">About</span></button>
      </div>
      <div className="main">
        <nav className="sidebar" aria-label="Filters">
          {sideItem("All downloads", { kind: "all" }, counts.all)}
          {sideItem("Downloading", { kind: "status", v: "Downloading" }, counts.Downloading)}
          {sideItem("Waiting", { kind: "status", v: "Queued" }, counts.Queued)}
          {sideItem("Paused", { kind: "status", v: "Paused" }, counts.Paused)}
          {sideItem("Finished", { kind: "status", v: "Completed" }, counts.Completed)}
          {sideItem("Failed", { kind: "status", v: "Error" }, counts.Error)}
          <div className="side-h"><span>Queues</span>
            <button className="btn icon ghost sm" aria-label="Manage queues" onClick={() => setModal({ type: "queues" })}><Icon n="plus" /></button></div>
          {st.queues.map((qq) => sideItem(qq.name, { kind: "queue", v: qq.id }, qCount(qq.id), qq.active ? "running" : qq.schedule.enabled ? "scheduled" : ""))}
        </nav>
        <div className="content">
          <div className="table-wrap" role="table" aria-label="Downloads" onMouseDown={(e) => { if (e.target === e.currentTarget) setSel(new Set()); }}>
            <div className="thead" role="row">
              <div><input type="checkbox" aria-label="Select all" checked={rows.length > 0 && rows.every((d) => sel.has(d.id))}
                onChange={(e) => setSel(e.target.checked ? new Set(rows.map((d) => d.id)) : new Set())} /></div>
              <Head k="name" label="Name" /><Head k="total" label="Size" cls="col-size" /><Head k="percent" label="Progress" />
              <Head k="speed" label="Speed" cls="col-speed" /><div className="h col-eta">ETA</div><Head k="status" label="Status" /><Head k="created" label="Added" cls="col-added" /><div />
            </div>
            {rows.length === 0 ? <div className="empty">{empty}</div> : rows.map((d) => (
              <div key={d.id} className={"row" + (sel.has(d.id) ? " sel" : "")} role="row" aria-selected={sel.has(d.id)}
                onMouseDown={(e) => { if (e.button === 0 && e.target.type !== "checkbox") onRowClick(e, d); }}
                onContextMenu={(e) => onCtx(e, d)}
                onDoubleClick={() => d.status === "Completed" ? api("/api/open", { id: d.id }) : act(d.status === "Downloading" ? "pause" : "resume", [d.id])}>
                <div><input type="checkbox" aria-label={"Select " + d.name} checked={sel.has(d.id)}
                  onChange={() => { setSel((s) => { const n = new Set(s); n.has(d.id) ? n.delete(d.id) : n.add(d.id); return n; }); lastRef.current = d.id; }} /></div>
                <div className="cell-name"><FileBadge name={d.name} />
                  <div className="nm"><div className="t" title={d.name}>{d.name}</div>
                    <div className={"s" + (d.status === "Error" ? " err" : "")} title={d.error || d.note}>
                      {d.status === "Error" ? d.error : d.note || (d.status === "Downloading" && !d.resumable && d.total ? "Single connection" : "")}</div></div></div>
                <div className="num col-size">{d.total ? fmtBytes(d.total) : "-"}</div>
                <div className="progress"><div className={"bar " + d.status}><i style={{ width: d.percent + "%" }} /></div>
                  <div className="p"><span>{d.total ? d.percent + "%" : d.downloaded ? fmtBytes(d.downloaded) : ""}</span><span>{d.total ? fmtBytes(d.downloaded) : ""}</span></div></div>
                <div className="num col-speed">{fmtSpeed(d.speed)}</div>
                <div className="num col-eta">{fmtEta(d.eta)}</div>
                <div><span className={"badge " + d.status}>{d.status === "Queued" ? "Waiting" : d.status === "Error" ? "Failed" : d.status}</span></div>
                <div className="num col-added">{fmtDate(d.created)}</div>
                <div className="acts">
                  {d.status === "Downloading" && <button className="btn icon ghost sm" aria-label="Pause" onClick={() => act("pause", [d.id])}><Icon n="pause" /></button>}
                  {["Paused", "Queued", "Error"].includes(d.status) && <button className="btn icon ghost sm" aria-label={d.status === "Error" ? "Retry" : "Resume"} onClick={() => act("resume", [d.id])}>{d.status === "Error" ? <Icon n="refresh" /> : <Play />}</button>}
                  <button className="btn icon ghost sm" aria-label="Show in Finder" onClick={() => api("/api/reveal", { id: d.id })}><Icon n="folder" /></button>
                </div>
              </div>
            ))}
          </div>
          {one && detailOpen && <Detail d={one} />}
        </div>
      </div>
      <div className="footer">
        <span><b>{counts.all}</b> download{counts.all === 1 ? "" : "s"}</span>
        <span><b>{counts.Downloading}</b> active</span>
        <span className="spacer" style={{ flex: 1 }} />
        {one && <button className="btn ghost sm" onClick={() => setDetailOpen(!detailOpen)}>{detailOpen ? "Hide details" : "Show details"}</button>}
        <span>Down <b>{fmtSpeed(st.stats.speed)}</b></span>
        <span>Free <b>{fmtBytes(st.stats.diskFree)}</b></span>
      </div>
      {ctx && <Ctx x={ctx.x} y={ctx.y} items={ctx.items} onClose={() => setCtx(null)} />}
      {modalEl}
      {st.pending.length > 0 && !modal && <CaptureModal items={st.pending} st={st} refresh={refresh} toast={toast} />}
      {st.pairRequests.length > 0 && <PairPrompt req={st.pairRequests[0]} refresh={refresh} />}
      {dragging && <div className="droptarget">Drop links to download</div>}
      <div className="toasts" aria-live="polite">{toasts.map((t) => <div key={t.id} className={"toast" + (t.kind === "err" ? " err" : "")}>{t.msg}</div>)}</div>
    </div>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(<App />);
