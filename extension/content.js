// PyIDM content script: IDM-style "Download this video" button + quality dialog.
//
// A small pill appears over any <video> while the pointer is over it (and for a
// few seconds after playback starts). Clicking it opens a dialog that lists the
// qualities PyIDM can fetch; picking one sends the job to the desktop app.
(() => {
  if (window.__pyidmContent) return;
  window.__pyidmContent = true;

  const MIN_W = 200, MIN_H = 110;
  const videos = new Set();
  let host, root, pill, panel, activeVideo = null, hideTimer = 0, panelOpen = false;

  const fmtSize = (n) => {
    if (!n) return "";
    const u = ["B", "KB", "MB", "GB"];
    let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return `${n.toFixed(i > 1 ? 1 : 0)} ${u[i]}`;
  };
  const fmtDur = (s) => (s ? `${Math.floor(s / 3600) ? Math.floor(s / 3600) + ":" : ""}${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}` : "");
  const send = (msg) => new Promise((res) => {
    try { chrome.runtime.sendMessage(msg, (r) => res(chrome.runtime.lastError ? null : r)); } catch { res(null); }
  });

  // ------------------------------------------------------------------ UI shell
  const CSS = `
    :host { all: initial; }
    * { box-sizing: border-box; font-family: system-ui, "Segoe UI", sans-serif; }
    .pill { position: fixed; z-index: 2147483647; display: none; align-items: center; gap: 6px;
      padding: 6px 12px 6px 9px; border: 0; border-radius: 999px; background: #2f7de1; color: #fff;
      font-size: 13px; font-weight: 600; cursor: pointer; box-shadow: 0 2px 10px rgba(0,0,0,.45); }
    .pill:hover { background: #1f6bd0; }
    .pill svg { width: 16px; height: 16px; }
    .panel { position: fixed; z-index: 2147483647; display: none; width: 340px; max-height: 80vh; overflow: auto;
      background: #fff; color: #1d2433; border-radius: 12px; box-shadow: 0 12px 40px rgba(0,0,0,.45); font-size: 13px; }
    .hd { display: flex; align-items: center; justify-content: space-between; padding: 12px 14px;
      background: #2f7de1; color: #fff; border-radius: 12px 12px 0 0; font-weight: 600; }
    .hd button { background: none; border: 0; color: #fff; font-size: 18px; cursor: pointer; line-height: 1; }
    .meta { display: flex; gap: 10px; padding: 12px 14px 4px; align-items: center; }
    .meta img { width: 88px; height: 50px; object-fit: cover; border-radius: 6px; background: #e6e9ef; flex: none; }
    .meta .t { font-weight: 600; line-height: 1.3; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
    .meta .s { color: #6b7385; font-size: 12px; margin-top: 2px; }
    .sec { padding: 10px 14px 2px; color: #6b7385; font-size: 11px; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; }
    .row { display: flex; align-items: center; gap: 8px; margin: 4px 10px; padding: 8px 10px; border-radius: 8px; background: #f2f5fa; }
    .row .q { font-weight: 700; min-width: 74px; }
    .row .d { flex: 1; color: #6b7385; font-size: 12px; }
    .row button { border: 0; border-radius: 6px; padding: 5px 12px; background: #2f7de1; color: #fff; font-weight: 600; cursor: pointer; }
    .row button:disabled { background: #2e9e5b; cursor: default; }
    .row button.fail { background: #c0392b; }
    .note { padding: 14px; color: #6b7385; line-height: 1.45; }
    .note b { color: #1d2433; }
    .err { color: #a83232; }
    .spin { display: inline-block; width: 12px; height: 12px; margin-right: 6px; vertical-align: -2px; border: 2px solid #c9d3e3;
      border-top-color: #2f7de1; border-radius: 50%; animation: s .8s linear infinite; }
    @keyframes s { to { transform: rotate(360deg); } }
    .ft { height: 8px; }
  `;
  const ICON = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m0 0l-5-5m5 5l5-5M5 21h14"/></svg>`;

  function build() {
    if (host) return;
    host = document.createElement("pyidm-ui");
    root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `<style>${CSS}</style>
      <button class="pill" part="pill">${ICON}<span>Download video</span></button>
      <div class="panel"></div>`;
    pill = root.querySelector(".pill");
    panel = root.querySelector(".panel");
    (document.documentElement || document.body).appendChild(host);
    pill.addEventListener("click", (e) => { e.stopPropagation(); e.preventDefault(); openPanel(); });
    pill.addEventListener("mousedown", (e) => e.stopPropagation());
    panel.addEventListener("click", (e) => e.stopPropagation());
    // click outside closes the panel (clicks inside our shadow root are retargeted to the host)
    document.addEventListener("click", (e) => {
      if (panelOpen && !e.composedPath().includes(host)) closePanel();
    }, true);
  }

  // --------------------------------------------------------- video tracking
  function eligible(v) {
    const r = v.getBoundingClientRect();
    if (r.width < MIN_W || r.height < MIN_H || r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) return false;
    // only extreme strips are skipped: portrait 9:16 reels/shorts must pass
    if (r.width > 4 * r.height || r.height > 3 * r.width) return false;
    const cs = getComputedStyle(v);
    if (cs.visibility === "hidden" || cs.display === "none" || +cs.opacity === 0) return false;
    // silent looping "cover" videos are usually page backgrounds, but reels look
    // the same, so a video that belongs to a post (has a permalink) always counts
    if (cs.objectFit === "cover" && v.loop && v.muted && permalinkFor(v) === location.href.split("#")[0]) return false;
    return true;
  }

  // IDM-style title: drop "(3) " unread counters, ▶ markers and the " - Site" suffix.
  // Link to the post/reel a <video> belongs to. On feeds (Instagram reels,
  // X, TikTok, Facebook, Shorts) the page URL is not the video you're looking
  // at, so we look for the nearest permalink around the element itself.
  const PERMALINK = [
    /\/(?:reels?|p|tv)\/(?!audio\b)[A-Za-z0-9_-]{5,}/,   // Instagram
    /\/status\/\d+/,                                   // X / Twitter
    /\/video\/\d+/,                                    // TikTok
    /\/shorts\/[A-Za-z0-9_-]{6,}/,                      // YouTube Shorts
    /\/(?:reel|videos)\/\d+|\/watch\/?\?v=\d+/,          // Facebook
  ];
  const isPermalink = (href) => PERMALINK.some((re) => re.test(href));

  function mostVisibleVideo() {
    let best = null, bestArea = 0;
    for (const v of videos) {
      if (!v.isConnected) continue;
      const r = v.getBoundingClientRect();
      const w = Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0));
      const h = Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0));
      if (w * h > bestArea) { bestArea = w * h; best = v; }
    }
    return best;
  }

  function permalinkFor(video) {
    const here = location.href.split("#")[0];
    if (!video) return here;
    // 1. reels/shorts feeds rewrite the address bar to the reel on screen
    if (isPermalink(location.pathname + location.search) && mostVisibleVideo() === video) return here;
    // 2. feeds wrap each post in an <article>: its first permalink is the post
    const art = video.closest('article, [role="article"]');
    if (art) {
      const link = firstPermalink(art);
      if (link) return link;
    }
    // 3. otherwise the nearest container that holds only this video
    let el = video.parentElement;
    for (let depth = 0; el && el !== document.body && depth < 14; depth++, el = el.parentElement) {
      if (el.querySelectorAll("video").length > 1) break;   // reached the whole feed
      const link = firstPermalink(el);
      if (link) return link;
    }
    return here;
  }

  // First permalink inside `root`, trimmed to the permalink itself
  // ("/p/ID/liked_by/" -> "/p/ID/").
  function firstPermalink(root) {
    for (const a of root.querySelectorAll("a[href]")) {
      const href = a.getAttribute("href") || "";
      for (const re of PERMALINK) {
        const m = href.match(re);
        if (!m) continue;
        try {
          const u = new URL(href, location.href);
          const at = u.pathname.indexOf(m[0]);
          if (at >= 0) return u.origin + u.pathname.slice(0, at + m[0].length) + (m[0].includes("?") ? "" : "/");
          return u.origin + u.pathname + u.search;   // e.g. Facebook /watch/?v=123
        } catch { /* bad href */ }
      }
    }
    return "";
  }

  function cleanTitle() {
    const og = document.querySelector('meta[property="og:title"]')?.content;
    let t = (top === window ? document.title : "") || og || document.title || "";
    t = t.replace(/^\(\d+\+?\)\s*/, "").replace(/[▶►⏵]\s*/g, "");
    const site = (document.querySelector('meta[property="og:site_name"]')?.content || "").trim();
    if (site && t.endsWith(" - " + site)) t = t.slice(0, -(site.length + 3));
    t = t.replace(/\s+[-|–]\s+(YouTube|Vimeo|Dailymotion|Facebook|Twitch|Instagram|X)$/i, "");
    return t.trim() || og || "video";
  }

  // Alt+click: let this one download go to the browser instead of PyIDM.
  document.addEventListener("mousedown", (e) => { if (e.altKey) send({ type: "grab:bypass" }); }, true);
  function scan() {
    document.querySelectorAll("video").forEach((v) => {
      if (videos.has(v)) return;
      videos.add(v);
      v.addEventListener("play", () => { if (eligible(v)) showFor(v, 4000); });
      v.addEventListener("loadedmetadata", () => { if (!v.paused && eligible(v)) showFor(v, 4000); });
    });
    for (const v of videos) if (!v.isConnected) videos.delete(v);
  }
  new MutationObserver(scan).observe(document.documentElement, { childList: true, subtree: true });
  scan();

  function place(v) {
    const r = v.getBoundingClientRect();
    const w = pill.offsetWidth || 150;
    pill.style.left = Math.max(4, Math.min(innerWidth - w - 4, r.right - w - 12)) + "px";
    pill.style.top = Math.max(4, r.top + 12) + "px";
  }
  function showFor(v, sticky = 0) {
    build();
    activeVideo = v;
    pill.style.display = "flex";
    place(v);
    clearTimeout(hideTimer);
    if (sticky) hideTimer = setTimeout(() => !hovering && hide(), sticky);
  }
  function hide() {
    if (!pill || panelOpen) return;
    pill.style.display = "none";
    activeVideo = null;
  }
  let hovering = false;
  document.addEventListener("mousemove", (e) => {
    if (panelOpen) return;
    let hit = null;
    for (const v of videos) {
      if (!v.isConnected || !eligible(v)) continue;
      const r = v.getBoundingClientRect();
      if (e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom) { hit = v; break; }
    }
    if (hit) { hovering = true; showFor(hit); }
    else if (hovering) {
      hovering = false;
      clearTimeout(hideTimer);
      hideTimer = setTimeout(() => !hovering && hide(), 1200);
    }
  }, { passive: true });
  const reposition = () => { if (activeVideo && pill && pill.style.display !== "none") { eligible(activeVideo) ? place(activeVideo) : hide(); } };
  addEventListener("scroll", reposition, { passive: true, capture: true });
  addEventListener("resize", reposition, { passive: true });
  document.addEventListener("fullscreenchange", () => {
    if (!host) return;
    const fs = document.fullscreenElement;
    if (fs && fs.tagName === "VIDEO") {
      // nothing can be drawn over a bare fullscreen <video>; hide until it exits
      if (panelOpen) closePanel();
      hide();
      return;
    }
    // player containers can host our UI so it stays visible in fullscreen
    (fs || document.documentElement).appendChild(host);
  });
  // single-page sites (YouTube etc.): close the panel when the video page changes
  let lastHref = location.href;
  setInterval(() => {
    if (location.href !== lastHref) {
      lastHref = location.href;
      if (panelOpen) closePanel();
    }
  }, 1000);

  // ------------------------------------------------------------------- panel
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function closePanel() { panelOpen = false; panel.style.display = "none"; }

  async function openPanel() {
    const video = activeVideo;
    panelOpen = true;
    const title = cleanTitle();
    const videoSrc = video?.currentSrc || video?.src || "";
    const permalink = permalinkFor(video);

    const pr = pill.getBoundingClientRect();
    panel.style.display = "block";
    panel.style.top = Math.max(8, Math.min(innerHeight - 200, pr.bottom + 8)) + "px";
    panel.style.left = Math.max(8, Math.min(innerWidth - 348, pr.right - 340)) + "px";
    const head = `<div class="hd"><span>PyIDM · Download video</span><button class="x" title="Close">×</button></div>`;
    const meta = (extra = {}) => `<div class="meta">${extra.thumbnail ? `<img src="${esc(extra.thumbnail)}" alt="">` : ""}<div><div class="t">${esc(extra.title || title)}</div><div class="s">${esc([extra.site, fmtDur(extra.duration)].filter(Boolean).join(" · "))}</div></div></div>`;
    const state = { title, files: [], streams: null };
    // a real site extractor knows the proper title; the generic one just echoes the raw page title
    const bestTitle = () => {
      const s = state.streams;
      if (!s?.title || /^(Generic|HTML5MediaEmbed)$/i.test(s.site || "")) return title;
      if (document.title && s.title.startsWith(document.title)) return title; // just the raw page title
      // social sites give every clip the same title ("Video by nasa"): add the id
      if (s.id && /^(Instagram|TikTok|Twitter|Facebook|FacebookReel)$/i.test(s.site || "") && !s.title.includes(s.id)) {
        return `${s.title} ${s.id}`;
      }
      return s.title;
    };

    const render = () => {
      let html = head + meta({ ...(state.streams || {}), title: bestTitle() });
      const s = state.streams;
      if (s?.pairing) {
        html += `<div class="note"><b>Allow this extension in PyIDM.</b><br>PyIDM is showing a “Connect browser extension?” prompt — click Allow, then click the button again.</div>`;
      } else if (s?.appDown) {
        html += `<div class="note"><b>PyIDM isn't running.</b><br>Start the PyIDM app, then click the button again.</div>`;
      } else {
        if (s?.options?.length) {
          html += `<div class="sec">Video qualities</div>` + s.options.map((o, i) => `
            <div class="row"><span class="q">${esc(o.label)}${o.fps > 30 ? ` <small>${o.fps}fps</small>` : ""}</span>
              <span class="d">${esc((o.ext || "").toUpperCase())}${o.size ? " · ~" + fmtSize(o.size) : ""}</span>
              <button data-s="${i}">Download</button></div>`).join("");
        }
        if (state.files.length) {
          html += `<div class="sec">Detected files</div>` + state.files.map((f, i) => `
            <div class="row"><span class="q">${esc(f.label)}</span>
              <span class="d">${f.size ? fmtSize(f.size) : "size unknown"}</span>
              <button data-f="${i}">Download</button></div>`).join("");
        }
        if (!s) html += `<div class="note"><span class="spin"></span>Looking for available qualities…</div>`;
        else if (!s.options?.length && !state.files.length)
          html += `<div class="note"><b>No downloadable video found.</b><br>${s.error ? `<span class="err">${esc(s.error)}</span><br>` : ""}Try pressing play first, then click the button again.</div>`;
        else if (!s.options?.length && s.error) html += `<div class="note err">${esc(s.error)}</div>`;
      }
      html += `<div class="ft"></div>`;
      panel.innerHTML = html;
      panel.querySelector(".x").onclick = closePanel;
      panel.querySelectorAll("button[data-s]").forEach((b) => (b.onclick = () => go(b, { stream: true, ...state.streams.options[+b.dataset.s], url: state.streams.sourceUrl })));
      panel.querySelectorAll("button[data-f]").forEach((b) => (b.onclick = () => go(b, { stream: false, ...state.files[+b.dataset.f] })));
    };
    const go = async (btn, item) => {
      btn.disabled = true;
      btn.textContent = "Sending…";
      const t = bestTitle();
      const res = await send({
        type: "grab:download", stream: item.stream, url: item.url, format: item.format,
        ext: item.ext, title: item.stream && item.label ? `${t} [${item.label}]` : t,
      });
      if (res?.ok) { btn.textContent = "Added ✓"; }
      else { btn.disabled = false; btn.classList.add("fail"); btn.textContent = "App offline"; }
    };

    render();
    send({ type: "grab:files", videoSrc }).then((r) => { state.files = r?.files || []; render(); });
    send({ type: "grab:streams", frameUrl: location.href, pageUrl: permalink }).then((r) => {
      state.streams = r || { options: [], error: "No response from the extension" };
      render();
    });
  }
})();
