"""A local HTTP file server for tests, with knobs to misbehave."""
from __future__ import annotations

import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Config:
    def __init__(self, data: bytes):
        self.data = data
        self.ranges = True           # honour Range requests
        self.send_length = True      # send Content-Length on 200
        self.bytes_per_sec = 0       # per-connection throttle, 0 = full speed
        self.drop_after = 0          # close each connection after N bytes (0 = never)
        self.max_conns = 0           # reply 503 above this many concurrent connections
        self.bad_ranges = False      # answer every Range with the file's start (broken proxy)
        self.etag = '"v1"'
        self.active = 0
        self.peak = 0
        self.requests = 0
        self.lock = threading.Lock()


def make_server(cfg: Config) -> tuple[ThreadingHTTPServer, str]:
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            with cfg.lock:
                cfg.requests += 1
                if cfg.max_conns and cfg.active >= cfg.max_conns:
                    busy = True
                else:
                    busy = False
                    cfg.active += 1
                    cfg.peak = max(cfg.peak, cfg.active)
            if busy:
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            try:
                self._serve()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                with cfg.lock:
                    cfg.active -= 1

        def _serve(self):
            data = cfg.data
            m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            if cfg.ranges and m:
                start = 0 if cfg.bad_ranges else int(m.group(1))
                end = int(m.group(2)) if m.group(2) else len(data) - 1
                end = min(end, len(data) - 1)
                body = data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            else:
                body = data
                self.send_response(200)
            if cfg.send_length or cfg.ranges and m:
                self.send_header("Content-Length", str(len(body)))
            else:
                self.send_header("Connection", "close")
            self.send_header("ETag", cfg.etag)
            self.send_header("Content-Disposition", 'attachment; filename="test file.bin"')
            self.end_headers()
            sent, step, t0 = 0, 16 * 1024, time.monotonic()
            while sent < len(body):
                if cfg.drop_after and sent >= cfg.drop_after:
                    self.close_connection = True
                    return            # premature close
                piece = body[sent:sent + step]
                self.wfile.write(piece)
                sent += len(piece)
                if cfg.bytes_per_sec:
                    ahead = sent / cfg.bytes_per_sec - (time.monotonic() - t0)
                    if ahead > 0:
                        time.sleep(ahead)
            if not cfg.send_length:
                self.close_connection = True

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/files/test.bin"
