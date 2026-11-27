import hashlib
import json
import os
import sys
import time
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fileserver import Config, make_server  # noqa: E402
from pyidm.core import Download, DownloadManager, DownloadTask, Segment, Status, Store  # noqa: E402
from pyidm.core.ratelimit import TokenBucket  # noqa: E402
from pyidm.core.server import ApiServer  # noqa: E402

MB = 1024 * 1024


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture(autouse=True)
def _fresh_host_limits():
    from pyidm.core import engine
    engine.HOST_LIMITS.clear()
    yield
    engine.HOST_LIMITS.clear()


@pytest.fixture
def server():
    cfg = Config(os.urandom(8 * MB))
    srv, url = make_server(cfg)
    yield cfg, url
    srv.shutdown()


def run(d: Download, limiter=None, timeout=60) -> Download:
    done = []
    t = DownloadTask(d, limiter, on_finish=lambda x: done.append(x))
    t.start()
    t._thread.join(timeout)
    assert done, "download did not finish in time"
    return d


def file_sha(d: Download) -> str:
    with open(d.path, "rb") as f:
        return sha(f.read())


def test_segmented_download(server, tmp_path):
    cfg, url = server
    cfg.bytes_per_sec = 4 * MB                       # per connection, so they overlap
    d = run(Download(url=url, save_dir=str(tmp_path), connections=8))
    assert d.status == Status.COMPLETED, d.error
    assert d.filename == "test file.bin"            # from Content-Disposition
    assert file_sha(d) == sha(cfg.data)
    assert cfg.peak > 1                              # really used parallel connections
    assert not os.path.exists(d.temp_path)


def test_dynamic_split_hands_work_to_idle_worker():
    d = Download(url="http://x", save_dir=".", size=10 * MB, resumable=True)
    d.segments = [Segment(0, 5 * MB - 1, 5 * MB), Segment(5 * MB, 10 * MB - 1, 0)]
    t = DownloadTask(d)
    t._active = {1}                                  # segment 1 is running, 0 is done
    idx = t._claim()
    assert idx == 2
    a, b = d.segments[1], d.segments[2]
    assert a.end + 1 == b.start and b.end == 10 * MB - 1
    assert abs(a.remaining - b.remaining) <= 1        # split in half


def test_pause_and_resume_after_restart(server, tmp_path):
    cfg, url = server
    cfg.bytes_per_sec = 512 * 1024                   # per connection; 4 conns ~2 MB/s
    store = Store(tmp_path / "db.sqlite3")
    d = Download(url=url, save_dir=str(tmp_path), connections=4)
    t = DownloadTask(d, on_persist=store.save)
    t.start()
    time.sleep(1.5)
    t.pause(wait=True)
    assert d.status == Status.PAUSED
    got = d.downloaded
    assert 0 < got < len(cfg.data)

    # "Restart the app": reload from SQLite and continue with a fresh task.
    cfg.bytes_per_sec = 0
    reloaded = Store(tmp_path / "db.sqlite3").load_all()[0]
    assert reloaded.downloaded == got
    cfg.requests = 0
    run(reloaded)
    assert reloaded.status == Status.COMPLETED, reloaded.error
    assert file_sha(reloaded) == sha(cfg.data)


def test_survives_dropped_connections(server, tmp_path):
    cfg, url = server
    cfg.drop_after = 700 * 1024                      # every connection dies early
    d = run(Download(url=url, save_dir=str(tmp_path), connections=4))
    assert d.status == Status.COMPLETED, d.error
    assert file_sha(d) == sha(cfg.data)


def test_server_without_range_support(server, tmp_path):
    cfg, url = server
    cfg.ranges = False
    d = run(Download(url=url, save_dir=str(tmp_path), connections=8))
    assert d.status == Status.COMPLETED, d.error
    assert not d.resumable and len(d.segments) == 1
    assert file_sha(d) == sha(cfg.data)


def test_unknown_size_stream(server, tmp_path):
    cfg, url = server
    cfg.ranges = False
    cfg.send_length = False
    d = run(Download(url=url, save_dir=str(tmp_path)))
    assert d.status == Status.COMPLETED, d.error
    assert d.size == len(cfg.data)
    assert file_sha(d) == sha(cfg.data)


def test_backs_off_when_server_limits_connections(server, tmp_path):
    cfg, url = server
    cfg.max_conns = 2
    d = run(Download(url=url, save_dir=str(tmp_path), connections=8))
    assert d.status == Status.COMPLETED, d.error
    assert cfg.peak <= 2
    assert file_sha(d) == sha(cfg.data)


def test_learns_per_host_connection_limit(server, tmp_path):
    from pyidm.core import engine
    cfg, url = server
    cfg.max_conns = 2
    cfg.bytes_per_sec = 2 * MB          # slow enough that workers overlap
    d = run(Download(url=url, save_dir=str(tmp_path), connections=8))
    assert d.status == Status.COMPLETED, d.error
    learned = engine.host_limit(url)
    assert 1 <= learned <= 2
    # the next download from that host opens no more than the learned limit
    cfg.max_conns, cfg.peak, cfg.bytes_per_sec = 0, 0, 0
    d2 = run(Download(url=url, save_dir=str(tmp_path), connections=8))
    assert d2.status == Status.COMPLETED, d2.error
    assert cfg.peak <= learned
    assert file_sha(d2) == sha(cfg.data)


def test_rejects_wrong_byte_range(server, tmp_path):
    cfg, url = server
    cfg.bad_ranges = True               # 206, but always from byte 0
    d = run(Download(url=url, save_dir=str(tmp_path), connections=4))
    assert d.status == Status.ERROR
    assert "wrong byte range" in d.error


def test_global_speed_limit(server, tmp_path):
    cfg, url = server
    cfg.data = cfg.data[: 3 * MB]
    t0 = time.monotonic()
    d = run(Download(url=url, save_dir=str(tmp_path), connections=4), limiter=TokenBucket(1 * MB))
    elapsed = time.monotonic() - t0
    assert d.status == Status.COMPLETED, d.error
    assert elapsed >= 2.3, elapsed                   # 3 MB at 1 MB/s (minus burst)


def test_file_changed_on_server_restarts(server, tmp_path):
    cfg, url = server
    cfg.bytes_per_sec = 512 * 1024
    d = Download(url=url, save_dir=str(tmp_path), connections=4)
    t = DownloadTask(d)
    t.start()
    time.sleep(1)
    t.pause()
    cfg.data, cfg.etag, cfg.bytes_per_sec = os.urandom(len(cfg.data)), '"v2"', 0
    run(d)
    assert d.status == Status.COMPLETED, d.error
    assert file_sha(d) == sha(cfg.data)              # new content, no stale bytes


def test_manager_queue_respects_max_concurrent(server, tmp_path):
    cfg, url = server
    cfg.data = cfg.data[: 2 * MB]
    cfg.bytes_per_sec = 1 * MB
    store = Store(tmp_path / "m.sqlite3")
    store.set_settings({"max_concurrent": 2, "download_dir": str(tmp_path)})
    m = DownloadManager(store)
    m.start()
    ds = [m.add(url) for _ in range(4)]
    time.sleep(0.8)
    assert sum(1 for d in ds if d.status == Status.DOWNLOADING) == 2
    deadline = time.time() + 40
    while time.time() < deadline and not all(d.status == Status.COMPLETED for d in ds):
        time.sleep(0.2)
    assert all(d.status == Status.COMPLETED for d in ds), [(d.status, d.error, d.filename) for d in ds]
    assert len({d.filename for d in ds}) == 4        # no name clashes: "test file (1).bin" ...
    m.shutdown()


def test_api_server_auth():
    added = []
    asked = []
    api = ApiServer(0, "s3cret", lambda p: added.append(p) or {"ok": True},
                    trusted={"chrome-extension://paired"}, on_pair_request=asked.append)
    # port 0: let the OS choose, then read it back
    assert api.start()
    port = api._httpd.server_address[1]

    def post(headers):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/add", data=json.dumps({"url": "https://e.com/a.zip"}).encode(),
            headers={"Content-Type": "application/json", **headers}, method="POST")
        try:
            return urllib.request.urlopen(req).status
        except urllib.error.HTTPError as e:
            return e.code

    assert post({}) == 403
    assert post({"Origin": "https://evil.example"}) == 403
    assert post({"X-PyIDM-Token": "wrong"}) == 403
    assert post({"X-PyIDM-Token": "s3cret"}) == 200
    assert post({"Origin": "chrome-extension://paired"}) == 200
    # an extension the user never approved is refused, and the app is asked once
    assert post({"Origin": "chrome-extension://other"}) == 403
    assert post({"Origin": "chrome-extension://other"}) == 403
    assert asked == ["chrome-extension://other"]
    api.trust("chrome-extension://other", True)
    assert post({"Origin": "chrome-extension://other"}) == 200
    assert len(added) == 3
    api.stop()


def test_api_rate_limit():
    from pyidm.core import server as srv
    api = ApiServer(0, "t", lambda p: {"ok": True})
    assert api.start()
    port = api._httpd.server_address[1]
    codes = []
    for _ in range(srv.RATE_LIMIT + 3):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/add", data=b'{"url": "https://e.com/x.zip"}',
            headers={"Content-Type": "application/json", "X-PyIDM-Token": "t"}, method="POST")
        try:
            codes.append(urllib.request.urlopen(req).status)
        except urllib.error.HTTPError as e:
            codes.append(e.code)
    assert codes[:srv.RATE_LIMIT] == [200] * srv.RATE_LIMIT
    assert set(codes[srv.RATE_LIMIT:]) == {429}
    api.stop()
