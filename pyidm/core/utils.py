"""Small helpers: filenames, categories, human-readable formatting."""
from __future__ import annotations

import os
import re
from urllib.parse import unquote, urlparse

CATEGORIES = {
    "Compressed": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".zst"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".epub", ".csv"},
    "Music": {".mp3", ".flac", ".wav", ".aac", ".ogg", ".m4a", ".opus", ".wma"},
    "Video": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".wmv", ".m4v", ".ts"},
    "Programs": {".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".apk", ".appimage", ".iso", ".bin"},
}

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def category_for(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    for cat, exts in CATEGORIES.items():
        if ext in exts:
            return cat
    return "Other"


def sanitize_filename(name: str) -> str:
    name = _INVALID.sub("_", name).strip(" .")
    return name[:200] or "download"


def filename_from_headers(content_disposition: str | None) -> str | None:
    if not content_disposition:
        return None
    # RFC 5987: filename*=UTF-8''na%C3%AFve.txt takes priority
    m = re.search(r"filename\*\s*=\s*([^']*)'[^']*'([^;]+)", content_disposition, re.I)
    if m:
        enc = m.group(1) or "utf-8"
        try:
            return unquote(m.group(2).strip().strip('"'), encoding=enc)
        except LookupError:
            return unquote(m.group(2).strip().strip('"'))
    m = re.search(r'filename\s*=\s*"([^"]+)"', content_disposition, re.I) or \
        re.search(r"filename\s*=\s*([^;]+)", content_disposition, re.I)
    return m.group(1).strip() if m else None


def filename_from_url(url: str) -> str:
    path = urlparse(url).path
    name = unquote(os.path.basename(path.rstrip("/")))
    return name or "download"


def unique_path(path: str) -> str:
    """Return ``path`` or ``name (1).ext``, ``name (2).ext``... if it exists."""
    if not os.path.exists(path) and not os.path.exists(path + ".pyidm"):
        return path
    root, ext = os.path.splitext(path)
    i = 1
    while True:
        cand = f"{root} ({i}){ext}"
        if not os.path.exists(cand) and not os.path.exists(cand + ".pyidm"):
            return cand
        i += 1


def human_size(n: float) -> str:
    if n is None or n < 0:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def human_speed(bps: float) -> str:
    return "" if bps <= 0 else human_size(bps) + "/s"


def human_eta(sec: float) -> str:
    if sec is None or sec < 0:
        return ""
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else (f"{m}m {s:02d}s" if m else f"{s}s")
