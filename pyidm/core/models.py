"""Plain data objects shared by the engine, the store and the GUI."""
from __future__ import annotations

import enum
import time
import uuid
from dataclasses import dataclass, field


class Status(str, enum.Enum):
    QUEUED = "queued"          # waiting for a free slot in the queue
    PAUSED = "paused"          # stopped by the user, resumable
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    ERROR = "error"

    @property
    def label(self) -> str:
        return self.value.capitalize()


@dataclass
class Segment:
    """A byte range [start, end] (inclusive) of the target file.

    ``downloaded`` counts bytes already written to disk for this range, so the
    next byte to fetch is ``start + downloaded``. ``end`` may shrink while the
    segment is running: that is how dynamic splitting hands half of a slow
    segment to an idle connection.
    """

    start: int
    end: int            # inclusive; -1 means "until the server stops" (unknown size)
    downloaded: int = 0

    @property
    def length(self) -> int:
        return -1 if self.end < 0 else self.end - self.start + 1

    @property
    def remaining(self) -> int:
        return -1 if self.end < 0 else self.length - self.downloaded

    @property
    def done(self) -> bool:
        return self.end >= 0 and self.downloaded >= self.length

    def to_dict(self) -> dict:
        return {"start": self.start, "end": self.end, "downloaded": self.downloaded}

    @classmethod
    def from_dict(cls, d: dict) -> "Segment":
        return cls(int(d["start"]), int(d["end"]), int(d.get("downloaded", 0)))


@dataclass
class Download:
    url: str
    save_dir: str
    filename: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    size: int = -1                 # -1 = unknown until probed / server didn't say
    resumable: bool = False        # server supports HTTP Range requests
    status: Status = Status.QUEUED
    connections: int = 8
    speed_limit: int = 0           # bytes/sec for this download only, 0 = unlimited
    segments: list[Segment] = field(default_factory=list)
    headers: dict = field(default_factory=dict)   # e.g. Cookie/Referer from the browser
    category: str = "Other"
    error: str = ""
    added_at: float = field(default_factory=time.time)
    completed_at: float = 0.0
    queue_pos: int = 0
    etag: str = ""
    last_modified: str = ""
    kind: str = "http"             # "http" = own engine, "media" = yt-dlp (video/stream)
    format: str = ""               # yt-dlp format selector for kind == "media"

    # live, not persisted
    speed: float = 0.0
    active_connections: int = 0

    @property
    def downloaded(self) -> int:
        return sum(s.downloaded for s in self.segments)

    @property
    def progress(self) -> float:
        if self.status == Status.COMPLETED:
            return 1.0
        if self.size <= 0:
            return 0.0
        return min(1.0, self.downloaded / self.size)

    @property
    def eta(self) -> float:
        if self.speed <= 0 or self.size <= 0:
            return -1
        return max(0.0, (self.size - self.downloaded) / self.speed)

    @property
    def path(self) -> str:
        import os
        return os.path.join(self.save_dir, self.filename)

    @property
    def temp_path(self) -> str:
        return self.path + ".pyidm"
