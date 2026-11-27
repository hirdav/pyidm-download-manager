"""SQLite persistence for downloads and settings.

Segment progress is saved here roughly once a second while a download runs.
Because each worker writes with an unbuffered file handle *before* it bumps
``segment.downloaded``, the saved number can only be lower than what is on
disk, never higher. After a crash we may re-fetch a few KB, but we never leave
a hole in the file.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path

from .models import Download, Segment, Status

SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    save_dir TEXT NOT NULL,
    filename TEXT NOT NULL,
    size INTEGER NOT NULL,
    resumable INTEGER NOT NULL,
    status TEXT NOT NULL,
    connections INTEGER NOT NULL,
    speed_limit INTEGER NOT NULL,
    segments TEXT NOT NULL,
    headers TEXT NOT NULL,
    category TEXT NOT NULL,
    error TEXT NOT NULL,
    added_at REAL NOT NULL,
    completed_at REAL NOT NULL,
    queue_pos INTEGER NOT NULL,
    etag TEXT NOT NULL DEFAULT '',
    last_modified TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'http',
    format TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "download_dir": str(Path.home() / "Downloads"),
    "max_concurrent": 3,
    "connections": 8,
    "global_speed_limit": 0,        # KB/s, 0 = unlimited
    "schedule_enabled": False,
    "schedule_start": "02:00",      # HH:MM local time
    "schedule_stop": "",            # optional HH:MM
    "server_port": 9614,
    "server_token": "",             # generated on first run
}


def default_data_dir() -> Path:
    base = os.environ.get("PYIDM_HOME")
    if base:
        return Path(base)
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "PyIDM"
    return Path.home() / ".pyidm"


class Store:
    def __init__(self, db_path: str | os.PathLike | None = None):
        if db_path is None:
            d = default_data_dir()
            d.mkdir(parents=True, exist_ok=True)
            db_path = d / "pyidm.sqlite3"
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            # migrate databases created before video support
            cols = {r["name"] for r in self._db.execute("PRAGMA table_info(downloads)")}
            for col in ("kind", "format"):
                if col not in cols:
                    default = "'http'" if col == "kind" else "''"
                    self._db.execute(f"ALTER TABLE downloads ADD COLUMN {col} TEXT NOT NULL DEFAULT {default}")
            self._db.commit()

    # ---------------------------------------------------------------- downloads
    def save(self, d: Download) -> None:
        row = (
            d.id, d.url, d.save_dir, d.filename, d.size, int(d.resumable),
            d.status.value, d.connections, d.speed_limit,
            json.dumps([s.to_dict() for s in d.segments]),
            json.dumps(d.headers), d.category, d.error, d.added_at,
            d.completed_at, d.queue_pos, d.etag, d.last_modified, d.kind, d.format,
        )
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO downloads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                row,
            )
            self._db.commit()

    def delete(self, download_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM downloads WHERE id=?", (download_id,))
            self._db.commit()

    def load_all(self) -> list[Download]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM downloads ORDER BY queue_pos, added_at").fetchall()
        out = []
        for r in rows:
            d = Download(
                url=r["url"], save_dir=r["save_dir"], filename=r["filename"], id=r["id"],
                size=r["size"], resumable=bool(r["resumable"]), status=Status(r["status"]),
                connections=r["connections"], speed_limit=r["speed_limit"],
                segments=[Segment.from_dict(s) for s in json.loads(r["segments"])],
                headers=json.loads(r["headers"]), category=r["category"], error=r["error"],
                added_at=r["added_at"], completed_at=r["completed_at"], queue_pos=r["queue_pos"],
                etag=r["etag"], last_modified=r["last_modified"], kind=r["kind"], format=r["format"],
            )
            # Anything that was mid-download when the app died goes back to the queue.
            if d.status == Status.DOWNLOADING:
                d.status = Status.QUEUED
            out.append(d)
        return out

    # ----------------------------------------------------------------- settings
    def get_settings(self) -> dict:
        s = dict(DEFAULT_SETTINGS)
        with self._lock:
            for r in self._db.execute("SELECT key, value FROM settings"):
                s[r["key"]] = json.loads(r["value"])
        return s

    def set_settings(self, values: dict) -> None:
        with self._lock:
            self._db.executemany(
                "INSERT OR REPLACE INTO settings VALUES (?, ?)",
                [(k, json.dumps(v)) for k, v in values.items()],
            )
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()
