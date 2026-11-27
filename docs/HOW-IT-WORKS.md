# How IDM works, and how PyIDM is built

This document has two parts:

1. **What we learned about Internet Download Manager (IDM)**: how its browser
   extension, download engine and video handling are put together.
2. **How PyIDM is built**: its architecture, and which IDM ideas it adopted
   (re-implemented from scratch) and where it deliberately does something else.

> **Clean-room note.** PyIDM contains no IDM code, strings or assets. IDM is
> described here only in terms of observed behaviour and design, written in our
> own words. PyIDM is an independent project, not affiliated with Tonec FZE or
> Internet Download Manager.

---

## Part 1: How IDM is built

### How we studied it

| What | Tool | Result |
|---|---|---|
| IDM Integration Module (the Chrome extension, v6.43.18) | [REA](https://github.com/morluto/rea) `analyze-javascript-application`, plus reading the unpacked extension | Complete. The code is minified and its strings are lightly obfuscated, but the whole design could be followed. |
| `IDMVMPrs64.dll` (video/manifest parser) | REA `analyze` with the Ghidra 12.2 provider | Complete binary overview. |
| `IDMan.exe` (main app and download engine, 6.7 MB) | REA + Ghidra | Ghidra's analysis did not finish within about 40 minutes. Findings come from the binary's strings, log messages and C++ class/method names, **not** from decompiled code. Mechanisms are medium confidence; exact numbers (timeouts, minimum segment size) were **not** recovered. |

Setup that was needed on Windows: Node ≥ 24.22, Ghidra 12.2, and **JDK 25**
(Ghidra 12.2 refuses JDK 21). REA's checkpoint mode isn't available on Windows,
so every REA call re-imports a large binary. For something the size of
`IDMan.exe`, build one analysed Ghidra project first (`analyzeHeadless`) and
point REA at it.

### The big picture

```mermaid
flowchart LR
  subgraph Browser
    CS[content script<br/>every frame] -- port per frame --> BG[service worker]
    PH[page hook<br/>wraps XHR / fetch] --> CS
  end
  BG -- "WebSocket 127.0.0.1 (preferred)<br/>or native messaging" --> APP[IDMan.exe]
  APP -- "rules, site handlers,<br/>show/hide panel" --> BG
  APP --> ENG[segmented engine]
  APP --> VID[manifest parser + remuxer]
```

**The key design decision: the extension is a thin sensor.** Almost every policy
lives in the desktop app and is pushed to the extension when it connects:

- which file types to capture or ignore, and which count as video;
- excluded sites and URLs, and MIME patterns;
- a per-URL rule table;
- small per-site handlers (selectors and patterns) for YouTube, Facebook,
  Vimeo, Instagram and others.

The extension observes the browser and reports what it sees. The app decides.

### Browser extension

**Watching the network.** The extension listens to every stage of
`chrome.webRequest`: before the request (with the body), before the headers are
sent (with the full request headers), headers received, response started,
completed and error. It classifies each response by status (200, 206 and 304
only), `Content-Type`, the `Content-Disposition` filename and the URL
extension, against a table of about 100 MIME-to-extension mappings. Images
loaded as images and ordinary HTML pages are dropped straight away.

**Streams.** HLS (`.m3u8`), DASH (`.mpd`) and F4M manifests are recognised, and
their **bodies are sent to the app**. The app parses the manifest rather than
the extension guessing from URLs.

**Page hook.** An injected script wraps `XMLHttpRequest` and `fetch` inside the
page itself. Matching requests are tagged with a marker header, so the
background can tie a network request to the page call that made it. The
response stream is copied (teed) to the app. This is how IDM sees manifests and
API replies that blob:/MSE players fetch, without downloading anything twice.
IDM never downloads `blob:` URLs. It always works from the network requests
behind them.

**Matching streams to the right `<video>`.** Every frame keeps its own
connection, and the last ~30 media URLs are remembered per frame. When the app
reports a stream, the content script picks the element in this order:

1. an element whose `src`, `currentSrc` or `<source>` matches the stream;
2. the focused element, or the one under the last mouse click;
3. the largest visible video with a sensible aspect ratio.

Background loops (`object-fit: cover`), hidden, off-screen and tiny elements are
skipped.

**The "Download this video" button is a native window, not page HTML.** The
content script measures the element (clipped by parent `overflow`, adjusted
for zoom). The background converts that to screen coordinates using the
browser window's position and estimated toolbar size, and the app draws its
own floating window there. Page CSS therefore can't affect it, and **the
quality list lives in the app**, not the page. The button hides on tab switch,
minimise, fullscreen, mouse-down, when the element is covered by something
opaque, or when it leaves the viewport. Updates are debounced (about 200 ms; it
reappears about 500 ms after scrolling stops).

**Talking to the app.** IDM tries a local WebSocket first and falls back to
Chrome native messaging. Messages use a compact length-prefixed format. For
each media or download request the extension sends a lot of context:

- the URL, plus the original URL before redirects;
- the **full raw request and response headers**;
- the POST body;
- cookies for both the final and the original URL;
- user agent, referrer, page URL, tab and frame;
- a cleaned page title (unread counters such as "(3)", play symbols and the
  " - Site" suffix removed, with `og:title` as fallback).

**Taking over downloads.**

1. `downloads.onCreated` **pauses the browser's download immediately**.
2. The extension matches it to the webRequest record and holds the filename
   decision while it asks the app.
3. If the app takes it, the browser's copy is cancelled; otherwise it resumes.

Modifier keys (for example Alt-click) can force IDM or bypass it. POST
downloads keep their body; if the body can't be read, the browser keeps the
download.

### Download engine (from strings and class names)

- **Chunk list.** A linked list of chunks, each with a start, an end, a
  connection and a done flag, saved per download so it can be resumed.
- **One temp file per chunk, joined at the end.** This needs extra free disk
  space while joining.
- **Gradual connections.** IDM opens one connection, then adds "optional"
  connections one at a time, rather than opening them all at once.
- **Dynamic splitting.** A free connection takes over part of the largest
  remaining range; there are separate routines to find the biggest free chunk
  and the slowest connection.
- **Racing the tail.** For the last piece, a second "alternative" connection
  downloads the same range, and whichever finishes first wins.
- **Range verification.** IDM checks that a new chunk doesn't start with the
  file's first bytes, which catches servers that ignore `Range`, and compares
  overlapping bytes between connections. On a mismatch it falls back to a
  single connection.
- **Per-server connection limits**, plus a global cap on open sockets.
- **Timeouts restart a connection** instead of failing the download.
- **Resume checks** are based on dates and size (Last-Modified); no ETag or
  `If-Range` use was seen.

### Video handling

- **HLS** is parsed in the main app: master-playlist variants (bandwidth,
  resolution, codecs), `#EXT-X-MEDIA` audio groups, byte ranges, fMP4 init
  segments and discontinuities.
- **DASH** is parsed in `IDMVMPrs64.dll` with an embedded MPD parser: periods,
  adaptation sets, representations (bandwidth, size, frame rate, codecs) and
  segment templates, timelines and lists. Content protection is detected.
- **Remuxing** is built in: TS, fMP4, MKV and WebM in; H.264, HEVC, AV1, VP9,
  AAC, AC-3, Opus and MP3 tracks; MP4 or MKA out. It can resume.
- YouTube video and audio are downloaded on separate threads and then merged.

---

## Part 2: How PyIDM is built

### Architecture

```mermaid
flowchart LR
  subgraph Chrome extension
    C[content.js<br/>button + quality panel] --> B[background.js<br/>capture, sniffing, headers]
  end
  B -- "HTTP JSON on 127.0.0.1:9614<br/>(paired extension only)" --> S[core/server.py]
  S --> GUI[gui/ PySide6]
  GUI --> M[core/manager.py<br/>queue, scheduler]
  M --> E[core/engine.py<br/>segmented HTTP]
  M --> V[core/media.py<br/>yt-dlp + ffmpeg]
  M --> DB[(core/store.py<br/>SQLite)]
```

| Module | Role |
|---|---|
| `core/engine.py` | Multi-connection HTTP engine: probe, plan segments, workers, dynamic split, finalize. |
| `core/media.py` | Video sites and HLS/DASH through yt-dlp; ffmpeg merges video and audio. |
| `core/manager.py` | Queue, concurrency, scheduler; the single source of truth. |
| `core/store.py` | SQLite persistence for downloads and settings. |
| `core/server.py` | Localhost JSON API for the extension: pairing, rate limit, header filtering. |
| `gui/` | PySide6 window, dialogs, theme (`gui/theme.py`). |
| `extension/` | Chrome MV3 extension. |

### Where PyIDM follows IDM

| IDM idea | PyIDM implementation |
|---|---|
| Dynamic splitting | An idle worker halves the running segment with the most bytes left (`engine._claim`). |
| Range verification | Every `206` reply's `Content-Range` must start at the requested byte, or the download stops with an error instead of corrupting the file. |
| Per-server connection limits | When a host refuses extra connections, PyIDM remembers the limit (`engine.HOST_LIMITS`, persisted in settings) and never exceeds it again. |
| Pause the browser's download first | `onCreated` pauses immediately, then hands over or resumes (and only resumes downloads it paused itself). |
| Capture request headers | `onBeforeSendHeaders` (with `extraHeaders`) records Origin, Authorization and CDN token headers per request and forwards them with the stream. |
| Match streams to the `<video>` | Sniffed items carry their frame. Ranking: the element's own `src`, then the same frame, then the newest. |
| Modifier-key bypass, excluded sites | Alt-click lets the browser download; a "Never capture on these sites" list. |
| Clean titles | Unread counters, ▶ and " - Site" are removed; `og:title` is the fallback. |
| Download all / selected links | The right-click menu sends a batch to a selection dialog in the app. |

### Where PyIDM deliberately differs

| Topic | IDM | PyIDM | Why |
|---|---|---|---|
| Temp files | One file per chunk, joined at the end | **One pre-allocated sparse file**; every worker writes at its own offset through its own handle | No join step and no need for double the disk space. |
| Crash safety | Chunk list in the registry | SQLite updated every second; bytes are written **before** the counter moves | The saved progress can lag the disk but never run ahead of it, so no gaps after a crash. |
| Button | Native window positioned over the page | In-page button inside a closed Shadow DOM | No native window code; the page's CSS can't reach the shadow root. |
| Quality list | Parsed by the app's own HLS/DASH code | yt-dlp extracts it; the result is cached for 10 minutes and reused for the download | yt-dlp already supports over a thousand sites. |
| Rules | Pushed from the app at connect | Fixed in the extension plus settings in the popup | Simpler to start with; moving rules into the app is a future option. |
| Transport | WebSocket or native messaging | Localhost HTTP with extension **pairing** (a one-time Allow prompt) | Works without installing a native host; pairing stops other extensions from using the API. |

### Choices PyIDM made for its own reasons

- **YouTube cookies.** With logged-in browser cookies, YouTube often gives
  yt-dlp no downloadable formats. For YouTube PyIDM tries without cookies first
  and uses them only as a fallback; other sites try cookies first. The
  download uses whichever variant worked.
- **Reels and social feeds.** On feeds the page URL isn't the video you're
  watching. The content script finds the post's own link: on Instagram's
  reels feed that's the address bar; on the home feed it's the permalink in the
  post's `<article>`, trimmed (`/p/ID/liked_by/` becomes `/p/ID/`). This also
  works on X, TikTok, Facebook and YouTube Shorts. Page-supplied links must be
  same-site http(s).
- **Guardrails.**
  - Downloads replayed from browser history are ignored (only items that
    started in the last 15 s are captured).
  - Finished files still on disk aren't silently downloaded again.
  - Only one browser dialog is open at a time; requests arriving meanwhile go
    into one list.
  - At most 30 add requests per minute per caller.
  - The API only answers on 127.0.0.1.
- **UI cost.** The download list repaints only rows whose values changed, and
  colours come from the Qt palette rather than per-item stylesheet rules (idle
  refresh dropped from about 39 ms to 0.5 ms).

### Testing

`tests/` runs a local HTTP server that can be told to misbehave: throttle,
drop connections, ignore `Range`, send wrong ranges, cap concurrent
connections, hide `Content-Length` or change the file mid-download. Every
result is checked byte for byte with SHA-256. There are also tests for API
auth, pairing and rate limiting, plus a GUI smoke test. CI runs on Linux and
Windows with Python 3.11 and 3.13.

### Ideas still open (from the IDM study)

- Ramp connections up gradually and race the last slow segment.
- Choose the segment to split by estimated finish time, not just bytes left.
- Restart stalled connections without counting them as errors.
- Choose audio-language and subtitle tracks.
- Support downloads that are POST requests.
- Detect DRM up front from DASH `ContentProtection` / HLS `KEYFORMAT`.
