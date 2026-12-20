// Crimson Download Manager - browser capture. Works as a Chromium service worker and a Firefox background script.
if (typeof importScripts === "function") importScripts("common.js");

function hostOf(u) { try { return new URL(u).hostname.toLowerCase(); } catch (e) { return ""; } }
function extOf(s) { const m = /\.([a-z0-9]{1,5})(?:$|[?#])/i.exec((s || "").split("/").pop()); return m ? m[1].toLowerCase() : ""; }

function shouldCapture(item, c) {
  if (!c.enabled || !c.token) return false;
  const url = item.finalUrl || item.url || "";
  if (!/^https?:/i.test(url)) return false;                       // blob:, data:, file: stay with the browser
  if (item.byExtensionId && item.byExtensionId !== X.runtime.id) return false;
  const host = hostOf(url);
  if ((c.excludedHosts || []).some((h) => h && (host === h || host.endsWith("." + h)))) return false;
  if (c.minSizeMB > 0 && item.fileSize > 0 && item.fileSize < c.minSizeMB * 1048576) return false;
  if (c.typeMode === "only") {
    const e = extOf(item.filename) || extOf(new URL(url).pathname);
    if (!e || !c.types.includes(e)) return false;
  }
  return true;
}
async function cookieHeader(url) {
  try {
    const list = await new Promise((resolve, reject) => {
      const p = X.cookies.getAll({ url }, (found) => resolve(found || []));    // Chrome calls back, Firefox returns a promise
      if (p && typeof p.then === "function") p.then((found) => resolve(found || []), reject);
    });
    return list.map((k) => k.name + "=" + k.value).join("; ");
  } catch (e) { return ""; }
}
// Cookies for each distinct site involved: the file link, the page it came from. The first URL's cookies are the default.
async function collectCookies(urls) {
  const byHost = {};
  let primary = "";
  const seen = new Set();
  for (const u of urls) {
    const host = /^https?:/i.test(u || "") ? hostOf(u) : "";
    if (!host || seen.has(host)) continue;
    seen.add(host);
    const c = await cookieHeader(u);
    if (c) byHost[host] = c;
    if (seen.size === 1) primary = c;
  }
  return { primary, byHost };
}
async function activeTabUrl() {
  try {
    if (!X.tabs || typeof X.tabs.query !== "function") return "";
    const tabs = await new Promise((resolve) => {
      const p = X.tabs.query({ active: true, lastFocusedWindow: true }, (t) => resolve(t || []));
      if (p && typeof p.then === "function") p.then((t) => resolve(t || []), () => resolve([]));
    });
    const url = tabs[0] && tabs[0].url;
    return /^https?:/i.test(url || "") ? url : "";
  } catch (e) { return ""; }
}
function flash(text) {
  try { X.action.setBadgeText({ text }); X.action.setBadgeBackgroundColor({ color: "#c8102e" }); setTimeout(() => X.action.setBadgeText({ text: "" }), 2500); } catch (e) {}
}

async function send(items) {
  return call("/api/capture", { items });
}

X.downloads.onCreated.addListener(async (item) => {
  try {
    const c = await getCfg();
    if (!shouldCapture(item, c)) return;
    const url = item.finalUrl || item.url;
    const origUrl = item.url || url;
    const rawName = (item.filename || "").split(/[\\/]/).pop();
    const name = /\.(crdownload|part|download|tmp)$/i.test(rawName) ? "" : rawName;
    const referer = item.referrer || (await activeTabUrl());
    const ck = await collectCookies([url, origUrl, referer]);
    const res = await send([{ url, originalUrl: origUrl !== url ? origUrl : undefined, referer,
                              filenameHint: name || undefined, userAgent: navigator.userAgent,
                              cookie: ck.primary, cookiesByHost: ck.byHost, size: item.fileSize > 0 ? item.fileSize : 0 }]);
    if (res && res.ok) {                                          // only cancel the browser's copy once the app has it
      X.downloads.cancel(item.id, () => X.downloads.erase({ id: item.id }, () => {}));
      flash("+1");
    }
  } catch (e) { /* app closed or not paired: let the browser download it normally */ }
});

let menuBusy = false;
let menuAgain = false;

function createMenu(props) {
  return new Promise((resolve) => {
    try {
      X.contextMenus.create(props, () => {
        void (X.runtime && X.runtime.lastError);
        resolve();
      });
    } catch (e) { resolve(); }
  });
}

function setupMenus() {
  if (menuBusy) { menuAgain = true; return; }
  menuBusy = true;
  try {
    X.contextMenus.removeAll(async () => {
      void (X.runtime && X.runtime.lastError);
      try {
        await createMenu({ id: "cdm-link", title: "Download with Crimson", contexts: ["link", "image", "video", "audio"] });
        await createMenu({ id: "cdm-selection", title: "Download selected links with Crimson", contexts: ["selection"] });
      } finally {
        menuBusy = false;
        if (menuAgain) { menuAgain = false; setupMenus(); }
      }
    });
  } catch (e) {
    menuBusy = false;
  }
}
X.runtime.onInstalled.addListener(setupMenus);
if (X.runtime.onStartup) X.runtime.onStartup.addListener(setupMenus);

X.contextMenus.onClicked.addListener(async (info, tab) => {
  try {
    const referer = info.pageUrl || (tab && tab.url) || "";
    let urls = [];
    if (info.menuItemId === "cdm-link") urls = [info.linkUrl || info.srcUrl].filter(Boolean);
    if (info.menuItemId === "cdm-selection" && tab) {
      const out = await X.scripting.executeScript({
        target: { tabId: tab.id, allFrames: false },
        func: () => {
          const sel = getSelection(), set = new Set();
          for (let i = 0; i < sel.rangeCount; i++) {
            const r = sel.getRangeAt(i);
            const root = r.commonAncestorContainer.nodeType === 1 ? r.commonAncestorContainer : r.commonAncestorContainer.parentElement;
            if (root && root.closest && root.closest("a[href]")) set.add(root.closest("a[href]").href);
            if (root) root.querySelectorAll("a[href]").forEach((a) => { if (sel.containsNode(a, true)) set.add(a.href); });
          }
          return Array.from(set);
        },
      });
      urls = (out && out[0] && out[0].result) || [];
    }
    urls = urls.filter((u) => /^https?:/i.test(u));
    if (!urls.length) return flash("0");
    const items = [];
    for (const u of urls.slice(0, 200)) {
      const ck = await collectCookies([u, referer]);
      items.push({ url: u, referer, userAgent: navigator.userAgent, cookie: ck.primary, cookiesByHost: ck.byHost });
    }
    let res;
    try {
      res = await send(items);
    } catch (e) {
      if (e && e.message === "app-not-running" && openInApp(items[0], referer, tab)) return;
      throw e;
    }
    flash(res && res.ok ? "+" + items.length : "!");
  } catch (e) { flash("!"); }
});

// The app is closed: crimson:// launches it and hands it the link.
function openInApp(item, referer, tab) {
  let link = "crimson://download?url=" + encodeURIComponent(item.url);
  if (referer) link += "&referer=" + encodeURIComponent(referer);
  link += "&ua=" + encodeURIComponent(navigator.userAgent);
  try {
    if (X.tabs && tab && tab.id != null && typeof X.tabs.update === "function") X.tabs.update(tab.id, { url: link });
    else if (X.tabs && typeof X.tabs.create === "function") X.tabs.create({ url: link });
    else return false;
    return true;
  } catch (e) { return false; }
}

// popup / options ask the background for a quick status
X.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg && msg.type === "status") {
    (async () => {
      const c = await getCfg();
      const port = await findApp();
      if (!port) return reply({ state: "offline", enabled: c.enabled });
      if (!c.token) return reply({ state: "unpaired", enabled: c.enabled });
      try { const s = await call("/api/ext/status"); reply({ state: "ok", enabled: c.enabled, info: s }); }
      catch (e) { reply({ state: e.message === "not-paired" ? "unpaired" : "offline", enabled: c.enabled }); }
    })();
    return true;
  }
});
