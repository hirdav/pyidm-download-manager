# PyIDM — a multi-connection download manager in Python

[![Tests](https://github.com/hirdav/pyidm-download-manager/actions/workflows/tests.yml/badge.svg)](https://github.com/hirdav/pyidm-download-manager/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

An Internet Download Manager–style app built with **Python + PySide6**: segmented
parallel downloads, dynamic segment splitting, pause/resume that survives
crashes, a queue with a scheduler and speed limits, and a Chrome extension that
hands browser downloads to the app.

![PyIDM main window](docs/screenshot.png)

## Features

| | |
|---|---|
| **Multi-connection downloads** | Files are split into up to 32 byte ranges fetched in parallel with HTTP `Range` requests, written straight into a pre-allocated file (no merge step). |
| **Dynamic segmentation** | When a connection finishes early it takes half of the slowest remaining segment, the trick IDM uses so a download never ends on one crawling connection. |
| **Pause / resume / crash recovery** | Segment progress is saved to SQLite every second. Pause, quit, or kill the process: it continues from the saved offsets. If the file changed on the server (ETag / Last-Modified / size) it restarts cleanly instead of producing a corrupt file. |
| **Server-friendly** | Remembers how many connections each server accepted before refusing more and never opens more than that again. Every `206` reply is checked to start at the requested byte, so a broken proxy can't silently corrupt the file. |
| **Resilience** | Retries with exponential back-off; dropped connections resume mid-segment; if the server refuses extra connections (429/503/403) workers back off instead of failing. Servers without Range support fall back to a single stream; unknown-size streams work too. |
| **Queue & scheduler** | Max simultaneous downloads, reorder the queue, “download later”, and start/stop the queue at set times. |
| **Speed limits** | Global cap and per-download cap (token buckets shared across all connections). |
| **Browser integration** | Manifest V3 Chrome/Edge extension captures downloads by file type or MIME, forwards cookies, referrer and user-agent (so logged-in downloads work), plus a “Download with PyIDM” right-click menu. Falls back to Chrome if the app isn't running. |
| **GUI** | Category sidebar (Video, Music, Compressed…), live speed/ETA, colour-coded status, IDM-style segment map, tray notifications. |

## Run it

```bash
git clone https://github.com/hirdav/pyidm-download-manager.git
cd pyidm-download-manager
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m pyidm
```

Data (database + settings) lives in `%APPDATA%\PyIDM` on Windows or `~/.pyidm`
elsewhere. Override with the `PYIDM_HOME` environment variable.

### Install the browser extension

1. Open `chrome://extensions` (or `edge://extensions`) and turn on **Developer mode**.
2. Click **Load unpacked** and pick the `extension/` folder.
3. Start PyIDM. The extension popup should say **Connected to PyIDM ✓**.

Click a download link and PyIDM's *Add download* dialog appears with the file
name and size already filled in.

### Download videos like IDM

Play a video on any page and a **Download video** button appears over it. Click
it to get a quality list (1080p, 720p, … audio only) with estimated sizes; pick
one and PyIDM downloads it in the background.

* Works on YouTube-style sites and HLS/DASH streams through **yt-dlp**
  (`pip install yt-dlp`, already in `requirements.txt`).
* Install **ffmpeg** (`winget install ffmpeg`) to get qualities above 360p/720p:
  most sites serve video and audio separately and ffmpeg joins them.
* Plain `.mp4`/`.webm` files the page loads are listed under *Detected files*
  and use PyIDM's own multi-connection engine.
* The PyIDM app must be running. After updating, reload the extension in
  `chrome://extensions`.
* The toolbar popup lists every media file and HLS/DASH stream the current tab
  has loaded, with a one-click **Get** button.
* The extension remembers the request headers the page used for each stream
  (Origin, Authorization, CDN tokens), so protected streams download instead of
  failing with 403.

### Reels and social feeds

On Instagram (reels feed, home feed, profile grid), X, TikTok, Facebook and
YouTube Shorts the button downloads **the video you are looking at**: the
extension finds that post's own link (the address bar on reels feeds, or the
post's permalink in the feed) instead of using the page address. Vertical
videos are labelled by their short side (a 1080×1920 reel is "1080p"), and the
post id is added to the file name so reels with the same caption never
overwrite each other.

### Safety guardrails

* **Pairing.** The app only accepts extensions you approved. The first time the
  extension connects, PyIDM asks *Connect browser extension?*; anything else
  installed in your browser is refused.
* **No history replays.** Only downloads that started in the last few seconds
  are captured, never items from the browser's download history.
* **No duplicates.** A link that already finished and is still on disk is not
  downloaded again silently; for normal clicks the Add dialog warns you first.
* **One dialog at a time.** Requests that arrive while a dialog is open are
  collected into a single list, and quitting always works.
* **Rate limit.** At most 30 add requests per minute per caller.
* **Same-site permalinks only**, http(s) URLs only, request headers filtered,
  and the API listens on 127.0.0.1 only.

### Browser shortcuts

* **Alt+click** a link to let the browser download it instead of PyIDM.
* **Never capture on these sites** (popup → Settings) excludes whole domains.
* Right-click a page → **Download all links with PyIDM** (or select text first
  for *selected links*): PyIDM shows the links with files pre-ticked, a filter
  box and a folder picker.

### Build a Windows .exe

```bash
pip install pyinstaller
python -m PyInstaller --noconfirm --name PyIDM --windowed --onefile -p . --collect-all yt_dlp pyidm/__main__.py
# -> dist/PyIDM.exe
```

### Tests

```bash
pip install pytest
pytest -q
```

The tests start a local HTTP server that can throttle, drop connections,
ignore `Range`, hide `Content-Length`, cap concurrent connections and change the
file mid-download, then check every result byte-for-byte with SHA-256.

## How it works

> For the full design write-up, including what we learned by studying IDM
> with [REA](https://github.com/morluto/rea) and how PyIDM compares, see
> **[docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md)**.

```
pyidm/
├── core/                  # no GUI imports: usable headless or from another UI
│   ├── models.py          # Download, Segment, Status
│   ├── engine.py          # probe → plan → workers → dynamic split → finalize
│   ├── manager.py         # queue, concurrency, scheduler, events
│   ├── store.py           # SQLite persistence (downloads + settings)
│   ├── ratelimit.py       # thread-safe token bucket
│   ├── server.py          # 127.0.0.1 JSON API for the extension
│   └── utils.py           # filenames, categories, formatting
├── gui/                   # PySide6 front end
│   ├── main_window.py
│   ├── dialogs.py
│   └── widgets.py         # table model, progress delegate, segment map
extension/                 # Chrome MV3 extension
tests/                     # pytest suite + misbehaving test server
```

**Download lifecycle** (`core/engine.py`)

1. **Probe**: `GET` with `Range: bytes=0-0`. A `206` + `Content-Range` gives the
   size and proves resume support; a `200` means a single connection.
2. **Plan**: split into *n* equal segments of at least 1 MiB and pre-allocate
   `<name>.pyidm` (sparse) at full size.
3. **Workers**: each thread claims a segment, requests
   `Range: bytes=<start+done>-<end>`, and writes chunks at their offsets.
4. **Dynamic split**: a worker with nothing to claim halves the running segment
   with the most bytes left. The running worker sees its shortened `end` on its
   next chunk and stops there.
5. **Finalize**: check the size, then rename `.pyidm` to the real name.

**Why crash recovery is safe.** Files are opened unbuffered, so `write()` reaches
the OS before `segment.downloaded` is incremented. The value saved to SQLite can
lag behind the data on disk, but it can never run ahead. After a crash you might
re-download a few KB, but the file never ends up with a gap.

**Concurrency model.** Threads, not asyncio: downloads are I/O-bound, `requests`
releases the GIL while waiting on sockets, and threads keep the code easy to
follow. One lock per download guards the segment table and file writes. The GUI
never touches worker threads directly; events cross over as queued Qt signals.

**Extension security.** The API binds to `127.0.0.1` only. Requests must come
from an extension origin (`chrome-extension://…`, which pages can't forge) or
carry the token shown in Settings. JSON-only bodies force a CORS pre-flight,
which web origins never pass.

```bash
# scripting example
curl -X POST http://127.0.0.1:9614/add \
  -H "Content-Type: application/json" -H "X-PyIDM-Token: <token from Settings>" \
  -d '{"url": "https://example.com/big.iso", "silent": true}'
```

## Why Python (and not Go or Rust)

A download manager is limited by the network, not by the language, and the
video grabbing depends on a Python library.

- **`yt-dlp` is a Python library.** PyIDM imports it directly, which gives
  extractors for hundreds of sites, format selection and progress hooks
  in-process. From Go or Rust you would have to bundle the `yt-dlp` binary and
  parse its output as a subprocess, or rewrite the extractors.
- **Downloads are I/O-bound.** Workers spend their time waiting on sockets and
  disk, and `requests` releases the GIL while waiting, so Python threads give
  real parallelism for multi-connection downloads. A faster language would
  barely change download throughput.
- **The GUI toolkit is mature.** PySide6 gives the full Qt toolkit: tables,
  tray, dialogs, theming. Go's GUI options are thinner for a desktop app like
  this.
- **The codebase stays small.** The whole app is a few thousand lines with
  three dependencies.

Go or Rust would be better in these respects:

- **Distribution.** Go produces one small static binary. PyIDM needs
  PyInstaller, and the bundle with Qt is much larger.
- **Startup time and memory.** Both are heavier with Python and Qt.
- **Very high concurrency.** Thousands of simultaneous connections are cheaper
  with goroutines than with OS threads. PyIDM runs a handful of connections per
  file, so it never gets near that.
- **CPU-heavy work.** Hashing or decrypting large files in pure Python would
  hit the GIL.

For a headless CLI downloader like `aria2`, with no GUI and no video-site
extraction, Go would be the better choice. For a desktop app whose key feature
depends on `yt-dlp`, Python fits.

## Roadmap

- Ramp connections up gradually and race the last slow segment on two connections
- Pick audio-language and subtitle tracks for videos
- POST downloads (form submissions that return a file)
- Checksum verification (paste a SHA-256 and verify on completion)
- Proxy support
- Firefox build of the extension (manifest tweaks only)
- Clipboard monitoring for copied download links

## Contributing

Issues and pull requests are welcome. Please run `pytest -q` before sending a PR;
the suite spins up a local misbehaving HTTP server, so it needs no network access.

## Disclaimer

PyIDM is an independent open-source project and is not affiliated with Tonec
or Internet Download Manager. Only download content you have the right to
download, and respect each site's terms of service.

## License

[MIT](LICENSE)
