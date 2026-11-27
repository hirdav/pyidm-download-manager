"""Video/stream grabbing: quality listing and downloading through yt-dlp.

The browser extension shows an IDM-style "Download this video" dialog. For that
it needs (1) the list of available qualities for the page or stream URL and
(2) a way to download the chosen one. yt-dlp does both for YouTube-style sites,
HLS (.m3u8) and DASH (.mpd) manifests; ffmpeg merges separate video+audio
streams. Plain files (an .mp4 URL) keep using our own multi-connection engine.
"""
from __future__ import annotations

import copy
import logging
import os
import re
import shutil
import threading
import time
from typing import Callable
from urllib.parse import urlparse

from .models import Download, Segment, Status
from .ratelimit import TokenBucket
from .utils import category_for, sanitize_filename

log = logging.getLogger("pyidm.media")

try:  # optional dependency: the app works without it, minus video grabbing
    import yt_dlp
except ImportError:  # pragma: no cover
    yt_dlp = None

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
STANDARD_HEIGHTS = (2160, 1440, 1080, 720, 480, 360, 240, 144)


def available() -> bool:
    return yt_dlp is not None


def have_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def _ydl_headers(headers: dict | None) -> dict:
    h = {"User-Agent": USER_AGENT}
    h.update({k: v for k, v in (headers or {}).items() if v})
    return h


def _size_of(f: dict | None, duration: float = 0) -> int:
    if not f:
        return 0
    size = f.get("filesize") or f.get("filesize_approx")
    if not size and duration and f.get("tbr"):
        size = f["tbr"] * 1000 / 8 * duration      # kbit/s * seconds
    return int(size or 0)


def _selector(height: int | None, merge: bool) -> str:
    if height is None:
        return "bv*+ba/b" if merge else "b"
    if merge:
        return f"bv*[height<={height}]+ba/b[height<={height}]/b"
    return f"b[height<={height}]/b"


# Extraction results reused at download time, so picking a quality doesn't
# re-run the (slow) extraction, and the download gets the same streams the
# user saw in the dialog. Stream URLs expire, so entries are short-lived.
_INFO_TTL = 10 * 60
_info_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = threading.Lock()


def _cache_put(url: str, info: dict) -> None:
    with _cache_lock:
        now = time.time()
        for k in [k for k, (t, _) in _info_cache.items() if now - t > _INFO_TTL]:
            del _info_cache[k]
        _info_cache[url] = (now, info)


def _cache_get(url: str) -> dict | None:
    with _cache_lock:
        hit = _info_cache.get(url)
        if hit and time.time() - hit[0] < _INFO_TTL:
            return copy.deepcopy(hit[1])
    return None


# Which header set worked for a URL (with or without the browser's cookies), so
# the download uses the same one the quality list came from.
_cookie_choice: dict[str, bool] = {}
_YT_HOST = re.compile(r"(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$", re.I)


def _header_variants(url: str, headers: dict | None) -> list[dict]:
    """Try orders for the request headers.

    Browser cookies help with logged-in/age-gated videos on most sites, but on
    YouTube a logged-in cookie set often makes yt-dlp's clients return no
    downloadable formats at all ("Requested format is not available"). So
    YouTube is tried without cookies first; everywhere else cookies go first.
    Either way the other variant is the fallback.
    """
    h = dict(headers or {})
    if "Cookie" not in h:
        return [h]
    bare = {k: v for k, v in h.items() if k != "Cookie"}
    if url in _cookie_choice:
        first = h if _cookie_choice[url] else bare
        return [first, bare if first is h else h]
    host = (urlparse(url).hostname or "")
    return [bare, h] if _YT_HOST.search(host) else [h, bare]


def _friendly(e: Exception) -> str:
    msg = str(e).replace("ERROR: ", "").splitlines()[0] if str(e) else e.__class__.__name__
    if "Requested format is not available" in msg:
        return "The site returned no downloadable formats for this video"
    if "Sign in to confirm" in msg or "age" in msg.lower() and "confirm" in msg.lower():
        return "This video needs you to be signed in (age-restricted or members-only)"
    return re.sub(r"^\[\w+\] [\w-]+: ", "", msg)[:200]


def _extract(url: str, headers: dict) -> dict:
    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True,
        "http_headers": _ydl_headers(headers), "socket_timeout": 20, "extract_flat": False,
        # list what exists even if the default format choice can't be satisfied
        "format": "bv*+ba/b/bv*/ba*/all",
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if info.get("_type") == "playlist" and info.get("entries"):
            info = next((e for e in info["entries"] if e), info)
        return ydl.sanitize_info(info)


def _has_media(info: dict) -> bool:
    fmts = info.get("formats") or ([info] if info.get("url") else [])
    return any(f.get("vcodec") != "none" or f.get("acodec") != "none"
               for f in fmts if f.get("ext") not in ("mhtml", None) or f.get("url"))


def list_formats(url: str, headers: dict | None = None) -> dict:
    """Return ``{title, thumbnail, duration, options: [...]}`` for a page/stream URL.

    Each option is ``{label, height, ext, size, format, kind}`` where ``format``
    is the yt-dlp selector to send back to :func:`download` and ``kind`` is
    ``video`` or ``audio``.
    """
    if yt_dlp is None:
        raise RuntimeError("yt-dlp is not installed (pip install yt-dlp)")
    info, error = None, None
    for h in _header_variants(url, headers):
        try:
            got = _extract(url, h)
        except Exception as e:  # yt_dlp.DownloadError etc.
            error = e
            continue
        if _has_media(got):
            info = got
            _cookie_choice[url] = "Cookie" in h
            break
        info = info or got
    if info is None:
        raise RuntimeError(_friendly(error))
    _cache_put(url, info)

    merge = have_ffmpeg()
    dur = float(info.get("duration") or 0)
    formats = info.get("formats") or ([info] if info.get("url") else [])
    clear = [f for f in formats if not f.get("has_drm")]
    if formats and not clear:
        raise RuntimeError("This video is DRM-protected and can't be downloaded")
    formats = clear
    # yt-dlp: codec "none" = track absent; None/missing = unknown (plain .mp4 links),
    # which we treat as a normal video file with sound.
    def is_audio_only(f):
        return f.get("vcodec") == "none" and f.get("acodec") != "none"

    videos = [f for f in formats if f.get("vcodec") != "none" and not is_audio_only(f)]
    audios = [f for f in formats if is_audio_only(f)]
    best_audio = max(audios, key=lambda f: f.get("abr") or f.get("tbr") or 0, default=None)

    by_height: dict[int, dict] = {}
    for f in videos:
        h = int(f.get("height") or 0)
        if not h:
            continue
        # prefer H.264 in MP4 (plays everywhere, remuxes cleanly), then bitrate
        vc = str(f.get("vcodec") or "")
        score = (vc.startswith(("avc1", "h264")), f.get("ext") == "mp4", f.get("tbr") or 0)
        if h not in by_height or score > by_height[h][0]:
            by_height[h] = (score, f)

    options = []
    for h in sorted(by_height, reverse=True):
        f = by_height[h][1]
        has_audio = f.get("acodec") != "none"  # unknown counts as muxed
        if not merge and not has_audio:
            continue  # can't join separate streams without ffmpeg
        vsize = _size_of(f, dur)
        # unknown video size -> show no size rather than just the audio's
        size = vsize + (_size_of(best_audio, dur) if vsize and best_audio and not has_audio else 0)
        w = int(f.get("width") or 0)
        short = min(h, w) if w else h          # 1080x1920 reel -> "1080p"
        options.append({
            "label": f"{short}p", "height": h, "ext": "mp4" if merge else f.get("ext", "mp4"),
            "size": size, "format": _selector(h, merge), "kind": "video",
            "fps": int(f.get("fps") or 0),
        })
    if not options and videos:  # live/HLS without height info
        top = max(videos, key=lambda f: (f.get("tbr") or 0, _size_of(f)))
        options.append({"label": "Best quality", "height": 0, "ext": top.get("ext") or "mp4",
                        "size": _size_of(top, dur), "format": _selector(None, merge), "kind": "video", "fps": 0})
    if best_audio or (not options and formats):
        options.append({
            "label": "Audio only", "height": 0, "ext": best_audio.get("ext", "m4a") if best_audio else "m4a",
            "size": _size_of(best_audio, dur), "format": "ba/b", "kind": "audio", "fps": 0,
        })
    return {
        "title": info.get("title") or "video",
        "id": str(info.get("id") or ""),
        "thumbnail": info.get("thumbnail") or "",
        "duration": int(info.get("duration") or 0),
        "site": info.get("extractor_key") or "",
        "ffmpeg": merge,
        "options": options,
    }


_MEDIA_EXTS = ("mp4", "mkv", "webm", "m4a", "mp3", "opus", "ogg", "mov", "flv", "ts")


def _free_basename(folder: str, base: str) -> str:
    """``base`` or ``base (2)``… so that no media file with that name exists yet."""
    def taken(b: str) -> bool:
        return any(os.path.exists(os.path.join(folder, f"{b}.{e}")) for e in _MEDIA_EXTS)
    if not taken(base):
        return base
    n = 2
    while taken(f"{base} ({n})"):
        n += 1
    return f"{base} ({n})"


class _Stop(Exception):
    pass


class MediaTask:
    """Same surface as :class:`DownloadTask` (start/pause/running) but driven by yt-dlp."""

    def __init__(
        self,
        download: Download,
        global_limiter: TokenBucket | None = None,
        on_persist: Callable[[Download], None] | None = None,
        on_finish: Callable[[Download], None] | None = None,
    ):
        self.d = download
        self.limiter = global_limiter
        self.on_persist = on_persist or (lambda d: None)
        self.on_finish = on_finish or (lambda d: None)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_persist = 0.0

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self.d.status, self.d.error = Status.DOWNLOADING, ""
        self._thread = threading.Thread(target=self._run, name=f"media-{self.d.id}", daemon=True)
        self._thread.start()

    def pause(self, wait: bool = True) -> None:
        self._stop.set()
        if wait and self._thread and threading.current_thread() is not self._thread:
            self._thread.join(timeout=15)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def set_speed_limit(self, bytes_per_sec: int) -> None:
        self.d.speed_limit = bytes_per_sec

    # ------------------------------------------------------------------ worker
    def _hook(self, p: dict) -> None:
        if self._stop.is_set():
            raise _Stop()
        d = self.d
        if p.get("status") == "downloading":
            total = p.get("total_bytes") or p.get("total_bytes_estimate") or 0
            done = p.get("downloaded_bytes") or 0
            if total:
                d.size = int(total)
            d.segments = [Segment(0, max(d.size, done) - 1 if (d.size or done) else -1, int(done))]
            d.speed = float(p.get("speed") or 0)
            d.active_connections = 1
            info_name = p.get("info_dict", {}).get("title")
            if info_name and not d.filename:
                pass  # name is set from the final path once known
            now = time.time()
            if now - self._last_persist > 1:
                self._last_persist = now
                self.on_persist(d)
        elif p.get("status") == "finished":
            fn = p.get("filename")
            if fn:
                d.filename = os.path.basename(fn)

    def _download(self, base: dict, variants: list[dict]) -> str:
        """Download with the first header set that works; return the output path."""
        d = self.d
        error: Exception | None = None
        for n, headers in enumerate(variants):
            with yt_dlp.YoutubeDL({**base, "http_headers": _ydl_headers(headers)}) as ydl:
                info = None
                cached = _cache_get(d.url) if n == 0 else None
                if cached:
                    try:  # reuse the extraction the quality dialog already did
                        info = ydl.process_ie_result(cached, download=True)
                    except _Stop:
                        raise
                    except Exception as e:  # expired stream URLs etc.: extract afresh
                        if self._stop.is_set():
                            raise _Stop() from e
                        log.info("cached info failed (%s); re-extracting", e)
                if info is None:
                    try:
                        info = ydl.extract_info(d.url, download=True)
                    except _Stop:
                        raise
                    except Exception as e:
                        if self._stop.is_set():
                            raise _Stop() from e
                        error = e
                        log.info("download attempt %d failed (%s)", n + 1, e)
                        continue
                if info.get("_type") == "playlist" and info.get("entries"):
                    info = next((e for e in info["entries"] if e), info)
                _cookie_choice[d.url] = "Cookie" in headers
                return (info.get("requested_downloads") or [{}])[0].get("filepath") or ydl.prepare_filename(info)
        raise error or RuntimeError("download failed")

    def _run(self) -> None:
        d = self.d
        try:
            if yt_dlp is None:
                raise RuntimeError("yt-dlp is not installed")
            os.makedirs(d.save_dir, exist_ok=True)
            limit = 0
            for lim in (d.speed_limit, self.limiter.rate if self.limiter else 0):
                if lim:
                    limit = min(limit, lim) if limit else lim
            title = os.path.splitext(d.filename)[0] if d.filename else ""
            if title and not d.segments:
                # Different videos can share a title ("Video by nasa" on every
                # reel). yt-dlp would treat the existing file as "already
                # downloaded" and hand back the wrong video, so pick a free name.
                title = _free_basename(d.save_dir, sanitize_filename(title))
                d.filename = title
            tmpl = (sanitize_filename(title) if title else "%(title).150B") + ".%(ext)s"
            merge = have_ffmpeg()
            base = {
                "format": d.format or _selector(None, merge),
                "outtmpl": os.path.join(d.save_dir, tmpl),
                "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
                "progress_hooks": [self._hook],
                "concurrent_fragment_downloads": 8,
                "retries": 10, "fragment_retries": 10, "continuedl": True,
                "windowsfilenames": True, "restrictfilenames": False,
                **({"merge_output_format": "mp4"} if merge else {}),
                **({"ratelimit": limit} if limit else {}),
            }
            path = self._download(base, _header_variants(d.url, d.headers))
            if os.path.exists(path):
                d.filename, d.save_dir = os.path.basename(path), os.path.dirname(path)
                d.size = os.path.getsize(path)
                d.segments = [Segment(0, d.size - 1, d.size)]
            d.category = category_for(d.filename)
            d.status, d.completed_at = Status.COMPLETED, time.time()
        except _Stop:
            d.status = Status.PAUSED
        except Exception as e:  # yt_dlp.DownloadError and friends
            if self._stop.is_set():
                d.status = Status.PAUSED
            else:
                msg = _friendly(e)
                log.warning("media download failed: %s", msg)
                d.status, d.error = Status.ERROR, msg
        finally:
            d.speed = 0
            d.active_connections = 0
            self.on_persist(d)
            self.on_finish(d)
