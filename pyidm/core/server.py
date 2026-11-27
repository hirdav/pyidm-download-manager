"""Tiny localhost HTTP API the browser extension talks to.

Security model
--------------
* Binds to 127.0.0.1 only, so nothing on the network can reach it.
* A web page *can* send requests to localhost, so every request must either
  come from a browser extension (``Origin: chrome-extension://`` or
  ``moz-extension://``, which pages cannot forge) or carry the secret token
  shown in Settings (``X-PyIDM-Token``), which is how scripts/curl use it.
* Extensions must be **paired**: only extension IDs the user approved in the
  app are accepted. Any other installed extension gets 403 and the app asks
  the user once whether to allow it.
* Rate limit: at most ``RATE_LIMIT`` add requests per minute per caller, so a
  misbehaving or malicious extension can't flood the queue.
* POST bodies must be JSON, which forces a CORS pre-flight from any web page;
  we never approve pre-flights from web origins.
"""
from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

log = logging.getLogger("pyidm.server")

VERSION = "1.0"
EXT_ORIGINS = ("chrome-extension://", "moz-extension://", "extension://")
RATE_LIMIT = 30            # add/batch requests per caller per minute


class ApiServer:
    def __init__(self, port: int, token: str, on_add: Callable[[dict], dict],
                 on_formats: Callable[[dict], dict] | None = None,
                 trusted: set[str] | None = None,
                 on_pair_request: Callable[[str], None] | None = None):
        self.port = port
        self.trusted = set(trusted or ())          # approved extension origins
        self.on_pair_request = on_pair_request
        self._asked: set[str] = set()
        self._hits: dict[str, deque] = {}
        self._rate_lock = threading.Lock()
        self.token = token
        self.on_add = on_add
        self.on_formats = on_formats
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):     # keep the console quiet
                log.debug(fmt, *args)

            # -- helpers
            def _auth(self) -> str:
                """'ok', 'pair' (unknown extension: ask the user) or 'deny'."""
                tok = self.headers.get("X-PyIDM-Token", "")
                if tok and hmac.compare_digest(tok, server.token):
                    return "ok"
                origin = self.headers.get("Origin", "")
                if not origin.startswith(EXT_ORIGINS):
                    return "deny"
                if origin in server.trusted:
                    return "ok"
                if server.on_pair_request and origin not in server._asked:
                    server._asked.add(origin)
                    server.on_pair_request(origin)
                return "pair"

            def _origin_ok(self) -> bool:
                return self._auth() == "ok"

            def _deny(self):
                if self._auth() == "pair":
                    return self._send(403, {"error": "pairing_required",
                                            "message": "Allow this extension in the PyIDM window"})
                return self._send(403, {"error": "forbidden"})

            def _send(self, code: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                origin = self.headers.get("Origin", "")
                if origin.startswith(EXT_ORIGINS):
                    self.send_header("Access-Control-Allow-Origin", origin)
                self.end_headers()
                self.wfile.write(data)

            def _formats(self, payload: dict):
                url = str(payload.get("url", ""))
                if not url.lower().startswith(("http://", "https://")) or not server.on_formats:
                    return self._send(400, {"error": "http(s) url required"})
                try:
                    return self._send(200, server.on_formats(payload))
                except Exception as e:      # yt-dlp: unsupported site, no video, geo-block...
                    msg = str(e).replace("ERROR: ", "").splitlines()[0][:200] if str(e) else e.__class__.__name__
                    return self._send(200, {"error": msg, "options": []})

            # -- verbs
            def do_OPTIONS(self):
                origin = self.headers.get("Origin", "")
                if not origin.startswith(EXT_ORIGINS):
                    self.send_response(403)
                    self.end_headers()
                    return
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-PyIDM-Token")
                self.end_headers()

            def do_GET(self):
                if self.path == "/ping" and self._origin_ok():
                    self._send(200, {"app": "pyidm", "version": VERSION})
                else:
                    self._send(403 if self.path == "/ping" else 404, {"error": "forbidden"})

            def do_POST(self):
                if self.path not in ("/add", "/ping", "/formats", "/batch"):
                    return self._send(404, {"error": "not found"})
                if not self._origin_ok():
                    return self._deny()
                if self.path in ("/add", "/batch") and not server._allow_rate(
                        self.headers.get("Origin") or "token"):
                    return self._send(429, {"error": "too many requests, slow down"})
                if self.path == "/ping":
                    # POST so Chrome attaches the extension Origin header (it omits it on GET)
                    return self._send(200, {"app": "pyidm", "version": VERSION})
                if "application/json" not in self.headers.get("Content-Type", ""):
                    return self._send(415, {"error": "JSON required"})
                try:
                    length = min(int(self.headers.get("Content-Length", 0)), 1_000_000)
                    payload = json.loads(self.rfile.read(length) or b"{}")
                    if self.path == "/formats":
                        return self._formats(payload)
                    if self.path == "/batch":
                        links = [
                            {"url": str(x.get("url", "")), "text": str(x.get("text", ""))[:200]}
                            for x in (payload.get("links") or [])[:5000] if isinstance(x, dict)
                        ]
                        links = [x for x in links if x["url"].lower().startswith(("http://", "https://"))]
                        if not links:
                            return self._send(400, {"error": "no http(s) links"})
                        return self._send(200, server.on_add({**payload, "batch": links}) or {"ok": True})
                    url = str(payload.get("url", ""))
                    if not url.lower().startswith(("http://", "https://")):
                        return self._send(400, {"error": "http(s) url required"})
                    return self._send(200, server.on_add(payload) or {"ok": True})
                except (ValueError, json.JSONDecodeError):
                    return self._send(400, {"error": "bad request"})
                except Exception as e:
                    log.exception("add failed")
                    return self._send(500, {"error": str(e)})

        try:
            self._httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        except OSError as e:
            log.error("API server could not bind port %s: %s", self.port, e)
            return False
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="api", daemon=True)
        self._thread.start()
        log.info("API listening on http://127.0.0.1:%s", self.port)
        return True

    def _allow_rate(self, caller: str) -> bool:
        now = time.monotonic()
        with self._rate_lock:
            q = self._hits.setdefault(caller, deque())
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= RATE_LIMIT:
                return False
            q.append(now)
            return True

    def trust(self, origin: str, allowed: bool) -> None:
        """Record the user's answer to a pairing prompt."""
        if allowed:
            self.trusted.add(origin)
        else:
            self.trusted.discard(origin)

    def stop(self) -> None:
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def headers_from_payload(p: dict) -> dict:
    """Turn what the extension sends into request headers for the engine."""
    h = {}
    # Request headers the browser actually sent for this media request
    # (Origin, Authorization, CDN tokens...). Hop-by-hop / transport headers
    # are dropped: the engine sets its own Range, Host and encoding.
    skip = {"host", "range", "content-length", "connection", "accept-encoding", "if-range",
            "if-none-match", "if-modified-since", "upgrade-insecure-requests", "cookie", "transfer-encoding"}
    raw = p.get("headers")
    if isinstance(raw, dict):
        for k, v in list(raw.items())[:60]:
            k, v = str(k).strip(), str(v)
            if k and k.lower() not in skip and not k.lower().startswith(("sec-", ":")) and "\n" not in v and "\r" not in v:
                h[k] = v[:4096]
    if p.get("referrer"):
        h["Referer"] = p["referrer"]
    if p.get("cookies"):
        h["Cookie"] = p["cookies"]
    if p.get("userAgent"):
        h["User-Agent"] = p["userAgent"]
    return h
