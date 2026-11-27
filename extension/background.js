// PyIDM browser integration (Manifest V3 service worker).
//
// Two jobs:
// 1. Download capture. When Chrome starts a download that looks like a real file
//    we pause it at once, ask PyIDM to take it, then cancel Chrome's copy (or
//    resume it if the app is not running, the site is excluded, or the user
//    held Alt while clicking).
// 2. Video grabbing. webRequest sniffs media and HLS/DASH manifests per tab,
//    together with the request headers the page used, so the "Download video"
//    panel (content.js) can offer qualities that actually download.

const DEFAULTS = {
  enabled: true,
  port: 9614,
  minSizeKB: 0,
  extensions:
    "zip rar 7z tar gz bz2 xz iso img exe msi dmg pkg deb rpm apk appimage " +
    "mp4 mkv avi mov webm flv wmv m4v mp3 flac wav aac ogg m4a pdf epub",
  excludeSites: "",
};

async function settings() {
  return { ...DEFAULTS, ...(await chrome.storage.sync.get(DEFAULTS)) };
}

async function cookieHeader(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch {
    return "";
  }
}

async function appPost(path, payload, timeoutMs) {
  const { port } = await settings();
  const res = await fetch(`http://127.0.0.1:${port}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(timeoutMs),
  });
  return res.json();
}

async function sendToApp(payload, timeoutMs = 2000) {
  try {
    return !!(await appPost("/add", payload, timeoutMs)).ok;
  } catch {
    return false; // app not running
  }
}

// {alive, pairing}: pairing = app is running but hasn't approved this extension yet
async function pingStatus() {
  try {
    const r = await appPost("/ping", {}, 1000);
    return { alive: !!r.app, pairing: r.error === "pairing_required" };
  } catch {
    return { alive: false, pairing: false };
  }
}
async function ping() {
  return (await pingStatus()).alive;
}

// Ask to be paired as soon as the browser starts, so the approval prompt shows
// up in PyIDM before the first real download needs it.
chrome.runtime.onStartup.addListener(() => { pingStatus(); });

function extOf(name) {
  const clean = (name || "").split(/[?#]/)[0];
  const base = clean.split(/[\\/]/).pop() || "";
  const dot = base.lastIndexOf(".");
  return dot > 0 ? base.slice(dot + 1).toLowerCase() : "";
}

function hostOf(url) {
  try { return new URL(url).hostname.toLowerCase(); } catch { return ""; }
}

// "example.com, *.cdn.net" -> matches example.com and its subdomains
function siteExcluded(url, list) {
  const host = hostOf(url);
  return list.toLowerCase().split(/[\s,]+/).filter(Boolean).some((p) => {
    p = p.replace(/^\*\./, "");
    return host === p || host.endsWith("." + p);
  });
}

// ---------------------------------------------------------------------------
// Request headers, captured per request (Origin, Authorization, CDN tokens...)
// ---------------------------------------------------------------------------
const reqHeaders = new Map(); // requestId -> {name: value}
const KEEP_HEADER = /^(referer|origin|authorization|x-[\w-]+|accept|accept-language|user-agent)$/i;

chrome.webRequest.onBeforeSendHeaders.addListener(
  (d) => {
    if (d.tabId < 0) return;
    const h = {};
    for (const { name, value } of d.requestHeaders || []) if (KEEP_HEADER.test(name) && value) h[name] = value;
    reqHeaders.set(d.requestId, h);
    if (reqHeaders.size > 500) reqHeaders.delete(reqHeaders.keys().next().value);
  },
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other", "object"] },
  ["requestHeaders", "extraHeaders"]
);

// ---------------------------------------------------------------------------
// Download capture
// ---------------------------------------------------------------------------
let bypassUntil = 0; // Alt+click in a page: let the next download go to Chrome

// Chrome can report items from its download *history* through onCreated
// (browser start, extension reload, history sync). Only a download that is
// running right now and started moments ago is a real new click.
const MAX_AGE_MS = 15000;
function isFreshDownload(item) {
  if (item.state && item.state !== "in_progress") return false;
  const started = Date.parse(item.startTime || "");
  return !Number.isFinite(started) || Date.now() - started < MAX_AGE_MS;
}

function shouldCapture(item, cfg) {
  if (!isFreshDownload(item)) return false;
  const url = item.finalUrl || item.url || "";
  if (!/^https?:/i.test(url)) return false; // skip blob:, data:, file:
  if (item.byExtensionId === chrome.runtime.id) return false; // our own fallback
  if (Date.now() < bypassUntil) return false;
  if (cfg.excludeSites && (siteExcluded(url, cfg.excludeSites) || siteExcluded(item.referrer || "", cfg.excludeSites))) return false;
  if (cfg.minSizeKB > 0 && item.fileSize > 0 && item.fileSize < cfg.minSizeKB * 1024) return false;
  const wanted = new Set(cfg.extensions.toLowerCase().split(/[\s,]+/).filter(Boolean));
  const ext = extOf(item.filename) || extOf(url);
  if (wanted.has(ext)) return true;
  const mime = (item.mime || "").toLowerCase();
  return /^(video|audio)\//.test(mime) || /(zip|x-7z|x-rar|octet-stream|x-msdownload|x-iso9660|pdf)/.test(mime);
}

async function handOver(url, { referrer = "", filename = "", headers = null } = {}) {
  return sendToApp({
    url,
    referrer,
    filename,
    headers,
    cookies: await cookieHeader(url),
    userAgent: navigator.userAgent,
  });
}

chrome.downloads.onCreated.addListener(async (item) => {
  const cfg = await settings();
  if (!cfg.enabled || !shouldCapture(item, cfg)) return;
  // Pause first so Chrome doesn't race ahead while we talk to the app.
  let paused = false;
  try { await chrome.downloads.pause(item.id); paused = true; } catch { /* not pausable yet */ }
  const url = item.finalUrl || item.url;
  const name = (item.filename || "").split(/[\\/]/).pop();
  const ok = await handOver(url, { referrer: item.referrer, filename: name });
  try {
    if (ok) {
      await chrome.downloads.cancel(item.id);
      await chrome.downloads.erase({ id: item.id });
    } else if (paused) {
      await chrome.downloads.resume(item.id); // only undo our own pause
    }
  } catch {
    /* already finished or gone */
  }
});

// ---------------------------------------------------------------------------
// Context menus
// ---------------------------------------------------------------------------
chrome.runtime.onInstalled.addListener(() => {
  pingStatus(); // triggers the pairing prompt in PyIDM
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "pyidm-download", title: "Download with PyIDM", contexts: ["link", "video", "audio", "image"] });
    chrome.contextMenus.create({ id: "pyidm-selected", title: "Download selected links with PyIDM", contexts: ["selection"] });
    chrome.contextMenus.create({ id: "pyidm-all", title: "Download all links with PyIDM", contexts: ["page"] });
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId === "pyidm-all" || info.menuItemId === "pyidm-selected") {
    let links = [];
    try {
      const [res] = await chrome.scripting.executeScript({
        target: { tabId: tab.id, frameIds: [info.frameId || 0] },
        func: collectLinks,
        args: [info.menuItemId === "pyidm-selected"],
      });
      links = res?.result || [];
    } catch {
      return; // e.g. chrome:// pages
    }
    if (!links.length) return;
    await appPost("/batch", { referrer: tab.url, userAgent: navigator.userAgent, links }, 5000).catch(() => {});
    return;
  }
  const url = info.linkUrl || info.srcUrl;
  if (!url) return;
  const ok = await handOver(url, { referrer: tab?.url || "" });
  if (!ok) chrome.downloads.download({ url }); // app not running: normal browser download
});

// Runs in the page: links (and media sources) in the whole page or the selection.
function collectLinks(selectedOnly) {
  const seen = new Set();
  const out = [];
  const add = (href, text) => {
    try {
      const u = new URL(href, location.href);
      if (!/^https?:$/.test(u.protocol)) return;
      u.hash = "";
      const s = u.href;
      if (seen.has(s)) return;
      seen.add(s);
      out.push({ url: s, text: (text || "").trim().replace(/\s+/g, " ").slice(0, 200) });
    } catch { /* bad URL */ }
  };
  let nodes = [];
  if (selectedOnly) {
    const sel = getSelection();
    for (let i = 0; i < sel.rangeCount; i++) {
      const frag = sel.getRangeAt(i).cloneContents();
      nodes.push(...frag.querySelectorAll("a[href], area[href], img[src], video[src], source[src], audio[src]"));
      // bare URLs typed in the selected text
      for (const m of sel.toString().matchAll(/https?:\/\/[^\s"'<>]+/g)) add(m[0], "");
    }
  } else {
    nodes = [...document.querySelectorAll("a[href], area[href], img[src], video[src], source[src], audio[src]")];
  }
  for (const n of nodes) add(n.getAttribute("href") || n.getAttribute("src"), n.textContent || n.getAttribute("alt") || "");
  return out.slice(0, 2000);
}

// ---------------------------------------------------------------------------
// Video grabbing (IDM-style "Download this video")
// ---------------------------------------------------------------------------
const MANIFEST_RE = /\.(m3u8|mpd)(\?|$)/i;
const FILE_RE = /\.(mp4|webm|mkv|mov|m4v|mp3|m4a|aac|ogg|opus|flac|wav)(\?|$)/i;
const SEGMENT_RE = /\.(ts|m4s|m4f|aac)(\?|$)|\/(seg|chunk|frag)[-_]?\d+/i;
// Sites whose players fetch DASH pieces (video-only / audio-only tracks) that
// look like files but aren't the whole video: the page extractor handles them.
const SKIP_HOST_RE = /(^|\.)(googlevideo\.com|doubleclick\.net|googlesyndication\.com|fbcdn\.net|cdninstagram\.com|tiktokcdn\.com|tiktokcdn-us\.com|video\.twimg\.com)$/i;
const RANGE_PARAMS = ["bytestart", "byteend", "range", "rn", "rbuf"];
const MIN_FILE_BYTES = 300 * 1024;

// Sniffed media per tab, mirrored to storage.session so it survives the
// service worker being suspended between page load and the user's click.
const sniffed = new Map(); // tabId -> Map(key -> item)
let restored = null;
function restore() {
  restored ||= chrome.storage.session.get("sniffed").then(({ sniffed: saved }) => {
    for (const [tabId, items] of Object.entries(saved || {})) {
      if (!sniffed.has(+tabId)) sniffed.set(+tabId, new Map(items.map((i) => [i.key, i])));
    }
  }).catch(() => {});
  return restored;
}
let saveTimer = 0;
function persist() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    const obj = {};
    for (const [tabId, m] of sniffed) obj[tabId] = [...m.values()].slice(-40);
    chrome.storage.session.set({ sniffed: obj }).catch(() => {});
  }, 300);
}
function forgetTab(tabId) {
  sniffed.delete(tabId);
  persist();
  chrome.action.setBadgeText({ tabId, text: "" }).catch(() => {});
}

function header(headers, name) {
  const h = (headers || []).find((x) => x.name.toLowerCase() === name);
  return h ? h.value : "";
}

function classify(url, mime) {
  mime = (mime || "").toLowerCase();
  if (/mpegurl|dash\+xml/.test(mime) || MANIFEST_RE.test(url)) return "manifest";
  if (mime.startsWith("text/") || mime.startsWith("image/") || mime.includes("json")) return "";
  if (/^(video|audio)\//.test(mime) || FILE_RE.test(url)) return "file";
  return "";
}

// The same file fetched in byte ranges via query parameters -> one entry, full file.
function stripRangeParams(url) {
  try {
    const u = new URL(url);
    let changed = false;
    for (const p of RANGE_PARAMS) if (u.searchParams.has(p)) { u.searchParams.delete(p); changed = true; }
    u.hash = "";
    return changed ? u.href : url.split("#")[0];
  } catch {
    return url.split("#")[0];
  }
}

chrome.webRequest.onResponseStarted.addListener(
  (d) => {
    const headers = reqHeaders.get(d.requestId);
    reqHeaders.delete(d.requestId);
    if (d.tabId < 0 || ![200, 206, 304].includes(d.statusCode)) return;
    if (SKIP_HOST_RE.test(hostOf(d.url))) return;
    const mime = header(d.responseHeaders, "content-type");
    const kind = classify(d.url, mime);
    if (!kind) return;
    if (kind === "file" && SEGMENT_RE.test(d.url)) return; // HLS/DASH pieces: the manifest covers them
    // total size: Content-Range wins over Content-Length (range requests)
    const range = header(d.responseHeaders, "content-range").match(/\/(\d+)$/);
    const size = range ? +range[1] : +header(d.responseHeaders, "content-length") || 0;
    if (kind === "file" && size && size < MIN_FILE_BYTES) return;
    const url = kind === "file" ? stripRangeParams(d.url) : d.url.split("#")[0];
    restore().then(() => {
      const tab = sniffed.get(d.tabId) || new Map();
      const prev = tab.get(url);
      tab.delete(url); // re-insert so the newest is last
      tab.set(url, {
        key: url, url, kind, mime, size: Math.max(size, prev?.size || 0), frameId: d.frameId,
        ext: extOf(url) || (mime.split("/")[1] || "").split(";")[0], headers: headers || prev?.headers || {},
        initiator: d.initiator || "", t: Date.now(),
      });
      while (tab.size > 60) tab.delete(tab.keys().next().value);
      sniffed.set(d.tabId, tab);
      persist();
      chrome.action.setBadgeBackgroundColor({ tabId: d.tabId, color: "#2f7de1" });
      chrome.action.setBadgeText({ tabId: d.tabId, text: String(tab.size) });
    });
  },
  { urls: ["<all_urls>"] },
  ["responseHeaders"]
);
chrome.webRequest.onErrorOccurred.addListener((d) => reqHeaders.delete(d.requestId), { urls: ["<all_urls>"] });

chrome.webRequest.onBeforeRequest.addListener(
  (d) => { if (d.type === "main_frame") restore().then(() => forgetTab(d.tabId)); },
  { urls: ["<all_urls>"], types: ["main_frame"] }
);
chrome.tabs.onRemoved.addListener((id) => restore().then(() => forgetTab(id)));

async function requestContext(url, referrer, headers) {
  return { url, referrer, headers: headers || null, cookies: await cookieHeader(url), userAgent: navigator.userAgent };
}

async function sizeOf(url) {
  try {
    const res = await fetch(url, { method: "HEAD", signal: AbortSignal.timeout(4000) });
    return +res.headers.get("content-length") || 0;
  } catch {
    return 0;
  }
}

function nameFromTitle(title) {
  return (title || "video").replace(/[\\/:*?"<>|]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 150) || "video";
}

function tabItems(tabId) {
  return [...(sniffed.get(tabId)?.values() || [])];
}

// Rank sniffed items: the <video>'s own src first, then same frame, then newest.
function rank(items, frameId, videoSrc) {
  const src = videoSrc ? stripRangeParams(videoSrc) : "";
  return items
    .map((i, n) => ({ i, score: (i.url === src ? 1000 : 0) + (i.frameId === frameId ? 100 : 0) + n / 1000 }))
    .sort((a, b) => b.score - a.score)
    .map((x) => x.i);
}

async function directFiles(tabId, frameId, videoSrc) {
  await restore();
  let items = tabItems(tabId).filter((i) => i.kind === "file");
  if (videoSrc && /^https?:/i.test(videoSrc) && !MANIFEST_RE.test(videoSrc) &&
      !items.some((i) => i.url === stripRangeParams(videoSrc))) {
    items.push({ url: stripRangeParams(videoSrc), kind: "file", size: await sizeOf(videoSrc), ext: extOf(videoSrc) || "mp4", frameId });
  }
  items = rank(items, frameId, videoSrc);
  return items.slice(0, 6).map((i) => ({ url: i.url, size: i.size, ext: i.ext || "mp4", label: (i.ext || "video").toUpperCase() }));
}

// Accept a page-supplied permalink only if it is http(s) and on the same site
// as the tab or frame that sent it, so a page can't point PyIDM elsewhere.
function safePageUrl(url, sender) {
  if (!url || !/^https?:/i.test(url)) return "";
  const site = (h) => h.split(".").slice(-2).join(".");
  const host = hostOf(url);
  const ok = [sender.tab?.url, sender.url].some((u) => u && site(hostOf(u)) === site(host));
  return ok ? url : "";
}

async function streamOptions(tabId, frameId, pageUrl, frameUrl) {
  await restore();
  const tries = [{ url: pageUrl }];
  if (frameUrl && frameUrl !== pageUrl && /^https?:/i.test(frameUrl)) tries.push({ url: frameUrl });
  const manifests = rank(tabItems(tabId).filter((i) => i.kind === "manifest"), frameId, "");
  tries.push(...manifests.slice(0, 3));
  let lastError = "";
  for (const t of tries) {
    try {
      const out = await appPost("/formats", await requestContext(t.url, pageUrl, t.headers), 60000);
      if (out.error === "pairing_required") return { pairing: true, options: [] };
      if (out.options?.length) return { ...out, sourceUrl: t.url };
      lastError = out.error || lastError;
    } catch (e) {
      if (e.name === "TimeoutError") lastError = "Timed out while analysing the video";
      else return { appDown: true, options: [] };
    }
  }
  return { options: [], error: lastError };
}

async function startDownload(msg, tabId, pageUrl) {
  await restore();
  const seen = sniffed.get(tabId)?.get(msg.url);
  const ctx = await requestContext(msg.url, pageUrl, seen?.headers);
  const title = nameFromTitle(msg.title);
  const payload = msg.stream
    ? { ...ctx, silent: true, kind: "media", format: msg.format, filename: title }
    : { ...ctx, silent: true, filename: `${title}.${msg.ext || "mp4"}` };
  return sendToApp(payload, 5000);
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  const tabId = sender.tab?.id;
  const frameId = sender.frameId ?? 0;
  switch (msg?.type) {
    case "ping":
    case "grab:ping":
      pingStatus().then(reply);
      return true;
    case "grab:bypass": // Alt+click: next download goes to Chrome
      bypassUntil = Date.now() + 3000;
      return false;
    case "grab:files":
      directFiles(tabId, frameId, msg.videoSrc).then((files) => reply({ files }));
      return true;
    case "grab:streams":
      // The content script sends the permalink of the video under the cursor
      // (e.g. the reel on screen); fall back to the tab URL.
      streamOptions(tabId, frameId, safePageUrl(msg.pageUrl, sender) || sender.tab?.url, msg.frameUrl)
        .then(reply)
        .catch((e) => reply({ options: [], error: String(e.message || e) }));
      return true;
    case "grab:download":
      startDownload(msg, tabId, sender.tab?.url || "").then((ok) => reply({ ok }));
      return true;
    case "popup:download":
      chrome.tabs.get(msg.tabId).then((tab) =>
        startDownload({ ...msg, format: "" }, msg.tabId, tab.url || "") // "" = best available
      ).then((ok) => reply({ ok }), () => reply({ ok: false }));
      return true;
    case "popup:media":
      restore().then(() => reply({ items: tabItems(msg.tabId).reverse() }));
      return true;
    default:
      return false;
  }
});
