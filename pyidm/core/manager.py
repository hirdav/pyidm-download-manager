"""DownloadManager: the queue, the scheduler and the single source of truth.

Queue model (kept deliberately simple):

* ``QUEUED``  - wants to run; starts as soon as a slot is free
                (``max_concurrent`` downloads run at once).
* ``PAUSED``  - idle until the user (or the scheduler) starts it.
* "Start queue" moves every unfinished download to ``QUEUED``;
  "Stop queue" pauses everything. The scheduler just presses those two
  buttons at the configured times.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import secrets
import threading
from typing import Callable

from . import engine
from .engine import DownloadTask
from .media import MediaTask
from .models import Download, Status
from .ratelimit import TokenBucket
from .store import Store
from .utils import category_for, sanitize_filename

log = logging.getLogger("pyidm.manager")

Listener = Callable[[str, Download], None]   # (event, download); event in added|updated|removed


class DownloadManager:
    def __init__(self, store: Store | None = None):
        self.store = store or Store()
        self.settings = self.store.get_settings()
        if not self.settings.get("server_token"):
            self.settings["server_token"] = secrets.token_urlsafe(16)
            self.store.set_settings({"server_token": self.settings["server_token"]})

        self._lock = threading.RLock()
        self.downloads: dict[str, Download] = {d.id: d for d in self.store.load_all()}
        self._tasks: dict[str, DownloadTask] = {}
        self._listeners: list[Listener] = []
        self.limiter = TokenBucket(int(self.settings["global_speed_limit"]) * 1024)
        engine.HOST_LIMITS.update({k: int(v) for k, v in (self.settings.get("host_limits") or {}).items()})

        self._sched_stop = threading.Event()
        self._sched_fired: dict[str, str] = {}
        self._sched_thread = threading.Thread(target=self._scheduler_loop, name="scheduler", daemon=True)

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        """Begin processing: resumes anything that was queued/running last session."""
        self._sched_thread.start()
        self._schedule()

    def shutdown(self) -> None:
        self._sched_stop.set()
        with self._lock:
            running = [(i, t) for i, t in self._tasks.items() if t.running]
        for _, t in running:
            t.pause(wait=False)
        for i, t in running:
            t.pause(wait=True)
            # Leave it queued so it resumes automatically on next launch.
            self.downloads[i].status = Status.QUEUED
            self.store.save(self.downloads[i])
        self.store.close()

    # ---------------------------------------------------------------- listeners
    def subscribe(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def _emit(self, event: str, d: Download) -> None:
        for fn in list(self._listeners):
            try:
                fn(event, d)
            except Exception:  # a broken listener must never kill a download
                log.exception("listener failed")

    # -------------------------------------------------------------------- API
    def add(
        self,
        url: str,
        save_dir: str | None = None,
        filename: str | None = None,
        headers: dict | None = None,
        start: bool = True,
        connections: int | None = None,
        speed_limit_kb: int = 0,
        kind: str = "http",
        format: str = "",
    ) -> Download:
        with self._lock:
            pos = max((d.queue_pos for d in self.downloads.values()), default=0) + 1
            d = Download(
                url=url.strip(),
                save_dir=save_dir or self.settings["download_dir"],
                filename=sanitize_filename(filename) if filename else "",
                headers={k: v for k, v in (headers or {}).items() if v},
                connections=int(connections or self.settings["connections"]),
                speed_limit=int(speed_limit_kb) * 1024,
                status=Status.QUEUED if start else Status.PAUSED,
                queue_pos=pos,
                kind=kind,
                format=format,
            )
            if d.filename:
                d.category = category_for(d.filename)
            self.downloads[d.id] = d
            self.store.save(d)
        self._emit("added", d)
        self._schedule()
        return d

    def resume(self, download_id: str) -> None:
        with self._lock:
            d = self.downloads.get(download_id)
            if not d or d.status in (Status.COMPLETED, Status.DOWNLOADING):
                return
            d.status, d.error = Status.QUEUED, ""
            self.store.save(d)
        self._emit("updated", d)
        self._schedule()

    def pause(self, download_id: str) -> None:
        with self._lock:
            d = self.downloads.get(download_id)
            task = self._tasks.get(download_id)
            if not d or d.status == Status.COMPLETED:
                return
            if not (task and task.running):
                d.status = Status.PAUSED
                self.store.save(d)
        if task and task.running:
            task.pause(wait=False)       # task thread will set PAUSED and call _on_finish
        else:
            self._emit("updated", d)

    def remove(self, download_id: str, delete_file: bool = False) -> None:
        with self._lock:
            task = self._tasks.pop(download_id, None)
        if task and task.running:
            task.pause(wait=True)
        with self._lock:
            d = self.downloads.pop(download_id, None)
            if not d:
                return
            self.store.delete(download_id)
        for p in ([d.temp_path] + ([d.path] if delete_file and d.status == Status.COMPLETED else [])):
            if d.filename and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    log.warning("could not delete %s", p)
        self._emit("removed", d)
        self._schedule()

    def start_queue(self) -> None:
        with self._lock:
            for d in self.downloads.values():
                if d.status in (Status.PAUSED, Status.ERROR):
                    d.status, d.error = Status.QUEUED, ""
                    self.store.save(d)
                    self._emit("updated", d)
        self._schedule()

    def stop_queue(self) -> None:
        for d in list(self.downloads.values()):
            if d.status in (Status.QUEUED, Status.DOWNLOADING):
                self.pause(d.id)

    def move(self, download_id: str, delta: int) -> None:
        """Move a download up (delta<0) or down (delta>0) in the queue."""
        with self._lock:
            order = sorted(self.downloads.values(), key=lambda x: x.queue_pos)
            idx = next((i for i, x in enumerate(order) if x.id == download_id), None)
            if idx is None:
                return
            j = max(0, min(len(order) - 1, idx + delta))
            order.insert(j, order.pop(idx))
            for pos, x in enumerate(order, 1):
                if x.queue_pos != pos:
                    x.queue_pos = pos
                    self.store.save(x)
        self._emit("updated", self.downloads[download_id])

    def update_settings(self, values: dict) -> None:
        with self._lock:
            self.settings.update(values)
            self.store.set_settings(values)
            self.limiter.set_rate(int(self.settings["global_speed_limit"]) * 1024)
        self._schedule()

    def find_existing(self, url: str, format: str = "") -> Download | None:
        """A finished download of the same link whose file is still on disk."""
        with self._lock:
            for d in self.downloads.values():
                if (d.url == url and d.status == Status.COMPLETED and d.format == (format or d.format)
                        and d.filename and os.path.exists(d.path)):
                    return d
        return None

    def snapshot(self) -> list[Download]:
        with self._lock:
            return sorted(self.downloads.values(), key=lambda x: x.queue_pos)

    # -------------------------------------------------------------- internals
    def _schedule(self) -> None:
        """Start queued downloads while there are free slots."""
        with self._lock:
            running = sum(1 for t in self._tasks.values() if t.running)
            free = int(self.settings["max_concurrent"]) - running
            if free <= 0:
                return
            waiting = sorted(
                (d for d in self.downloads.values()
                 if d.status == Status.QUEUED and not (d.id in self._tasks and self._tasks[d.id].running)),
                key=lambda x: x.queue_pos,
            )
            for d in waiting[:free]:
                cls = MediaTask if d.kind == "media" else DownloadTask
                task = cls(d, self.limiter, on_persist=self._on_persist, on_finish=self._on_finish)
                self._tasks[d.id] = task
                task.start()
                self._emit("updated", d)

    def _on_persist(self, d: Download) -> None:
        if d.id in self.downloads:
            self.store.save(d)

    def _on_finish(self, d: Download) -> None:
        with self._lock:
            self._tasks.pop(d.id, None)
            learned = dict(engine.HOST_LIMITS)
            if learned != (self.settings.get("host_limits") or {}):
                self.settings["host_limits"] = learned
                self.store.set_settings({"host_limits": learned})
        if d.id in self.downloads:
            log.info("%s -> %s %s", d.filename, d.status.value, d.error)
            self._emit("updated", d)
        # schedule from a fresh thread so we never start tasks on a dying task thread's stack
        threading.Thread(target=self._schedule, daemon=True).start()

    def _scheduler_loop(self) -> None:
        while not self._sched_stop.wait(15):
            s = self.settings
            if not s.get("schedule_enabled"):
                continue
            now = dt.datetime.now()
            today = now.strftime("%Y-%m-%d")
            hhmm = now.strftime("%H:%M")
            for key, action in (("schedule_start", self.start_queue), ("schedule_stop", self.stop_queue)):
                at = (s.get(key) or "").strip()
                if at and hhmm >= at and self._sched_fired.get(key) != today:
                    # Only fire within 2 minutes of the target so launching the app
                    # at 18:00 doesn't trigger a 02:00 start.
                    target = dt.datetime.combine(now.date(), dt.time.fromisoformat(at))
                    self._sched_fired[key] = today
                    if (now - target).total_seconds() <= 120:
                        log.info("scheduler: %s", key)
                        action()
