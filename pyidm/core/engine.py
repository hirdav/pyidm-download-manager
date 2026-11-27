"""The multi-connection download engine.

How a download runs
-------------------
1. **Probe.** Request ``Range: bytes=0-0``. A ``206`` with ``Content-Range``
   tells us the total size *and* that the server supports ranges. A plain
   ``200`` means one connection only, and no resume.
2. **Plan.** Split the file into up to ``connections`` equal segments (each at
   least ``MIN_SEGMENT`` bytes). The output file is pre-allocated so every
   worker can write straight to its own offset; nothing has to be merged.
3. **Download.** Each worker thread claims a segment and streams its range.
4. **Dynamic splitting (the IDM trick).** When a worker finishes and no
   segment is waiting, it finds the running segment with the most bytes left,
   cuts it in half, and takes the second half. Fast connections keep helping
   slow ones, so the download never ends with one connection crawling alone.
5. **Finish.** When every segment is complete the ``.pyidm`` temp file is
   renamed to the real filename.

Progress is persisted about once a second (see ``store.py``), so pause, app
restart and crashes all resume from where the bytes stopped.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Callable

import requests

from .models import Download, Segment, Status
from .ratelimit import TokenBucket
from .utils import category_for, filename_from_headers, filename_from_url, sanitize_filename, unique_path

log = logging.getLogger("pyidm.engine")

CHUNK = 64 * 1024
MIN_SEGMENT = 1024 * 1024          # never create segments smaller than 1 MiB
MAX_CONSECUTIVE_ERRORS = 8         # per download, reset whenever bytes arrive
CONNECT_TIMEOUT, READ_TIMEOUT = 15, 30
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PyIDM/1.0"
_NAME_LOCK = threading.Lock()
_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)")

# Connections each host accepted before refusing more (429/503/403 while others
# were running). Learned at runtime and persisted by the manager, so the next
# download from that server doesn't hammer it again (IDM keeps a similar
# per-server "max connections" table).
HOST_LIMITS: dict[str, int] = {}
_HOST_LOCK = threading.Lock()


def _host(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "").lower()


def host_limit(url: str) -> int:
    with _HOST_LOCK:
        return HOST_LIMITS.get(_host(url), 0)


def learn_host_limit(url: str, limit: int) -> None:
    host = _host(url)
    if not host or limit < 1:
        return
    with _HOST_LOCK:
        if HOST_LIMITS.get(host, 1 << 30) > limit:
            HOST_LIMITS[host] = limit
            log.info("%s: limiting to %d connection(s)", host, limit)


class FatalError(Exception):
    """An error retrying will not fix (404, file changed on the server, disk full...)."""


class TooManyConnections(Exception):
    """Server refused an extra connection (429/503/403 while others are running)."""


def probe(url: str, headers: dict | None = None, session: requests.Session | None = None) -> dict:
    """Ask the server about a URL without downloading it."""
    s = session or requests.Session()
    h = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **(headers or {}), "Range": "bytes=0-0"}
    with s.get(url, headers=h, stream=True, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), allow_redirects=True) as r:
        if r.status_code >= 400:
            raise FatalError(f"HTTP {r.status_code} {r.reason}")
        info = {
            "final_url": r.url,
            "size": -1,
            "resumable": False,
            "filename": filename_from_headers(r.headers.get("Content-Disposition")) or filename_from_url(r.url),
            "etag": r.headers.get("ETag", ""),
            "last_modified": r.headers.get("Last-Modified", ""),
            "content_type": r.headers.get("Content-Type", ""),
        }
        if r.status_code == 206:
            m = _CONTENT_RANGE.match(r.headers.get("Content-Range", ""))
            if m and m.group(3) != "*":
                info["size"] = int(m.group(3))
                info["resumable"] = True
        elif r.headers.get("Content-Length", "").isdigit():
            info["size"] = int(r.headers["Content-Length"])
    info["filename"] = sanitize_filename(info["filename"])
    return info


class DownloadTask:
    """Runs one :class:`Download` on a pool of worker threads."""

    def __init__(
        self,
        download: Download,
        global_limiter: TokenBucket | None = None,
        on_persist: Callable[[Download], None] | None = None,
        on_finish: Callable[[Download], None] | None = None,
    ):
        self.d = download
        self.global_limiter = global_limiter or TokenBucket(0)
        self.local_limiter = TokenBucket(download.speed_limit)
        self.on_persist = on_persist or (lambda d: None)
        self.on_finish = on_finish or (lambda d: None)

        self._lock = threading.Lock()       # guards segments, file writes, counters
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._workers: list[threading.Thread] = []
        self._active: set[int] = set()      # indices of segments currently claimed
        self._errors = 0
        self._fatal: str | None = None
        self._fh = None
        self._url = download.url

    # ------------------------------------------------------------------ control
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._fatal = None
        self._errors = 0
        self.d.status = Status.DOWNLOADING
        self.d.error = ""
        self._thread = threading.Thread(target=self._run, name=f"task-{self.d.id}", daemon=True)
        self._thread.start()

    def pause(self, wait: bool = True) -> None:
        self._stop.set()
        if wait and self._thread and threading.current_thread() is not self._thread:
            self._thread.join(timeout=10)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def set_speed_limit(self, bytes_per_sec: int) -> None:
        self.d.speed_limit = bytes_per_sec
        self.local_limiter.set_rate(bytes_per_sec)

    # -------------------------------------------------------------- main thread
    def _run(self) -> None:
        d = self.d
        try:
            self._prepare()
            self._open_file()
            self._spawn_workers()
            self._monitor()
            self._close_file()

            if self._fatal:
                d.status, d.error = Status.ERROR, self._fatal
            elif self._stop.is_set():
                d.status = Status.PAUSED
            elif all(s.done for s in d.segments) or (d.size == 0 and d.downloaded == 0):
                self._finalize()
            else:
                d.status, d.error = Status.ERROR, "Download stopped unexpectedly"
        except FatalError as e:
            d.status, d.error = Status.ERROR, str(e)
        except requests.RequestException as e:
            if self._stop.is_set():
                d.status = Status.PAUSED
            else:
                d.status, d.error = Status.ERROR, f"Network error: {e.__class__.__name__}"
        except OSError as e:
            d.status, d.error = Status.ERROR, f"Disk error: {e}"
        finally:
            self._close_file()
            d.speed = 0
            d.active_connections = 0
            self.on_persist(d)
            self.on_finish(d)

    def _prepare(self) -> None:
        """Probe the server and work out (or validate) the segment plan."""
        d = self.d
        for attempt in range(3):
            try:
                info = probe(d.url, d.headers)
                break
            except requests.RequestException:
                if attempt == 2 or self._stop.wait(2 * (attempt + 1)):
                    raise
        self._url = info["final_url"]

        if not d.filename:
            os.makedirs(d.save_dir, exist_ok=True)
            # Pick a free name and create its temp file in one step, so two
            # downloads of the same URL can't both claim "file (1).zip".
            with _NAME_LOCK:
                path = unique_path(os.path.join(d.save_dir, info["filename"]))
                open(path + ".pyidm", "wb").close()
            d.filename = os.path.basename(path)
            d.category = category_for(d.filename)

        changed = bool(d.segments) and (
            (d.size >= 0 and info["size"] != d.size)
            or (d.etag and info["etag"] and d.etag != info["etag"])
            or (d.last_modified and info["last_modified"] and d.last_modified != info["last_modified"])
        )
        if changed:
            log.info("%s changed on the server; restarting from zero", d.filename)
            d.segments = []

        d.size, d.resumable = info["size"], info["resumable"]
        d.etag, d.last_modified = info["etag"], info["last_modified"]

        have_partial = os.path.exists(d.temp_path)
        if d.segments and (not have_partial or not d.resumable):
            d.segments = []      # nothing usable on disk, or server can't resume

        if not d.segments:
            d.segments = self._plan(d.size, d.resumable, d.connections)
            if have_partial:
                open(d.temp_path, "wb").close()     # empty it, but keep the name reserved
        self.on_persist(d)

    @staticmethod
    def _plan(size: int, resumable: bool, connections: int) -> list[Segment]:
        if size <= 0 or not resumable:
            return [Segment(0, size - 1 if size > 0 else -1)]
        n = max(1, min(connections, size // MIN_SEGMENT))
        step = size // n
        segs = [Segment(i * step, (i + 1) * step - 1) for i in range(n)]
        segs[-1].end = size - 1
        return segs

    def _open_file(self) -> None:
        d = self.d
        os.makedirs(d.save_dir, exist_ok=True)
        if not os.path.exists(d.temp_path):
            open(d.temp_path, "wb").close()
        # Unbuffered: every write() goes straight to the OS, so the progress
        # counter can never get ahead of what is actually in the file.
        self._fh = open(d.temp_path, "r+b", buffering=0)
        if d.size > 0 and os.path.getsize(d.temp_path) < d.size:
            self._fh.truncate(d.size)           # sparse pre-allocation

    def _close_file(self) -> None:
        if self._fh:
            try:
                self._fh.close()
            finally:
                self._fh = None

    def _spawn_workers(self) -> None:
        n = self.d.connections if self.d.resumable and self.d.size > 0 else 1
        cap = host_limit(self._url)
        if cap:
            n = max(1, min(n, cap))
        self._workers = [
            threading.Thread(target=self._worker, name=f"w{i}-{self.d.id}", daemon=True) for i in range(n)
        ]
        for w in self._workers:
            w.start()
            time.sleep(0.05)     # stagger connection opens a little

    def _monitor(self) -> None:
        """Compute speed and persist progress until all workers exit."""
        d = self.d
        last_bytes, last_t = d.downloaded, time.monotonic()
        last_save = last_t
        while any(w.is_alive() for w in self._workers):
            time.sleep(0.5)
            now = time.monotonic()
            cur = d.downloaded
            inst = (cur - last_bytes) / max(now - last_t, 1e-6)
            d.speed = inst if d.speed == 0 else 0.7 * d.speed + 0.3 * inst
            last_bytes, last_t = cur, now
            with self._lock:
                d.active_connections = len(self._active)
            if now - last_save >= 1.0:
                self.on_persist(d)
                last_save = now
        for w in self._workers:
            w.join()

    def _finalize(self) -> None:
        d = self.d
        if d.size < 0:                    # unknown-size stream: size is what we got
            d.size = d.downloaded
        elif os.path.getsize(d.temp_path) != d.size:
            raise FatalError("Size mismatch after download")
        final = d.path
        if os.path.exists(final):
            final = unique_path(final)
            d.filename = os.path.basename(final)
        os.replace(d.temp_path, final)
        d.status = Status.COMPLETED
        d.completed_at = time.time()

    # ------------------------------------------------------------------ workers
    def _claim(self) -> int | None:
        """Pick a segment to work on, splitting a running one if needed."""
        with self._lock:
            segs = self.d.segments
            for i, s in enumerate(segs):
                if i not in self._active and not s.done:
                    self._active.add(i)
                    return i
            if not (self.d.resumable and self.d.size > 0):
                return None
            # Dynamic split: halve the active segment with the most bytes left.
            best = max(self._active, key=lambda i: segs[i].remaining, default=None)
            if best is None or segs[best].remaining < 2 * MIN_SEGMENT:
                return None
            victim = segs[best]
            pos = victim.start + victim.downloaded
            mid = pos + victim.remaining // 2
            new = Segment(mid, victim.end)
            victim.end = mid - 1          # the running worker sees this on its next chunk
            segs.append(new)
            idx = len(segs) - 1
            self._active.add(idx)
            return idx

    def _release(self, idx: int) -> None:
        with self._lock:
            self._active.discard(idx)

    def _worker(self) -> None:
        session = requests.Session()
        # Each connection writes through its own unbuffered handle, so one
        # worker's disk write never blocks the others (they touch disjoint ranges).
        fh = open(self.d.temp_path, "r+b", buffering=0)
        try:
            while not self._stop.is_set():
                idx = self._claim()
                if idx is None:
                    return
                try:
                    self._fetch(session, fh, idx)
                    with self._lock:
                        self._errors = 0
                except TooManyConnections:
                    with self._lock:
                        others = len(self._active) - 1
                    if others > 0:
                        log.info("server limited connections; worker leaving")
                        learn_host_limit(self._url, others)
                        return
                    self._backoff("server busy")
                except FatalError as e:
                    self._fatal = str(e)
                    self._stop.set()
                    return
                except (requests.RequestException, OSError) as e:
                    # Network hiccup: wait, then claim a segment again and continue
                    # from its saved offset. (Disk errors become FatalError in _fetch.)
                    self._backoff(e.__class__.__name__)
                finally:
                    self._release(idx)
        finally:
            session.close()
            fh.close()

    def _backoff(self, why: str) -> None:
        with self._lock:
            self._errors += 1
            n = self._errors
        if n > MAX_CONSECUTIVE_ERRORS:
            self._fatal = f"Too many errors (last: {why})"
            self._stop.set()
            return
        self._stop.wait(min(2 ** (n - 1), 15))

    def _fetch(self, session: requests.Session, fh, idx: int) -> None:
        d = self.d
        seg = d.segments[idx]
        if not d.resumable:
            # Can't continue mid-file: start this (single) segment from zero.
            seg.downloaded = 0
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **d.headers}
        want = seg.start + seg.downloaded
        if d.resumable:
            headers["Range"] = f"bytes={want}-{seg.end}"

        with session.get(self._url, headers=headers, stream=True,
                         timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)) as r:
            if r.status_code in (403, 429, 503) and len(self._active) > 1:
                raise TooManyConnections()
            if r.status_code in (404, 410):
                raise FatalError(f"HTTP {r.status_code}: file no longer available")
            if r.status_code >= 400:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            if d.resumable and r.status_code != 206:
                raise FatalError("Server stopped honouring Range requests")
            if d.resumable:
                # Some servers/proxies answer 206 but with the wrong bytes (often
                # from offset 0). Writing that at our offset would corrupt the file.
                m = _CONTENT_RANGE.match(r.headers.get("Content-Range", ""))
                if not m or int(m.group(1)) != want:
                    raise FatalError(
                        f"Server sent the wrong byte range (asked for {want}, got "
                        f"{r.headers.get('Content-Range') or 'none'})")

            for chunk in r.iter_content(CHUNK):
                if self._stop.is_set():
                    return
                if not chunk:
                    continue
                if not self.global_limiter.consume(len(chunk), self._stop):
                    return
                if not self.local_limiter.consume(len(chunk), self._stop):
                    return
                with self._lock:
                    pos = seg.start + seg.downloaded
                    if seg.end >= 0:
                        allowed = seg.end - pos + 1
                        if allowed <= 0:
                            return            # our range was split; the rest is someone else's
                        chunk = chunk[:allowed]
                # Write outside the lock. A split can shrink seg.end meanwhile; the
                # overlap is at most one chunk of identical bytes, and the counter
                # is clamped below, so it is harmless.
                try:
                    fh.seek(pos)
                    fh.write(chunk)
                except OSError as e:
                    raise FatalError(f"Disk error: {e.strerror or e}") from e
                with self._lock:
                    # only after the bytes reached the OS (crash safety, see store.py)
                    seg.downloaded += len(chunk)
                    if seg.end >= 0 and seg.downloaded > seg.length:
                        seg.downloaded = seg.length
                    if seg.done:
                        return

        if seg.end < 0:
            # Unknown size: the stream ending *is* the end of the file.
            with self._lock:
                seg.end = seg.start + seg.downloaded - 1
                d.size = seg.downloaded
            return
        if not seg.done and not self._stop.is_set():
            raise ConnectionError("connection closed early")
