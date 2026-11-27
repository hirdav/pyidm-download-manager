"""Thread-safe token bucket used for both the global and per-download speed caps."""
from __future__ import annotations

import threading
import time


class TokenBucket:
    def __init__(self, rate: int = 0):
        self._lock = threading.Lock()
        self._rate = 0
        self._tokens = 0.0
        self._last = time.monotonic()
        self.set_rate(rate)

    @property
    def rate(self) -> int:
        return self._rate

    def set_rate(self, bytes_per_sec: int) -> None:
        with self._lock:
            self._rate = max(0, int(bytes_per_sec))
            # Allow bursts of ~0.25 s worth of data so small chunks don't stall.
            self._tokens = min(self._tokens, self._capacity())
            self._last = time.monotonic()

    def _capacity(self) -> float:
        return max(self._rate * 0.25, 16 * 1024)

    def consume(self, n: int, stop: threading.Event | None = None) -> bool:
        """Block until ``n`` bytes may pass. Returns False if ``stop`` was set."""
        while True:
            with self._lock:
                if self._rate <= 0:
                    return True
                now = time.monotonic()
                self._tokens = min(self._capacity(), self._tokens + (now - self._last) * self._rate)
                self._last = now
                if self._tokens >= n or self._tokens >= self._capacity():
                    # Large requests are allowed to drive the bucket negative
                    # once it is full; the debt is paid back before the next one.
                    self._tokens -= n
                    return True
                wait = (min(n, self._capacity()) - self._tokens) / self._rate
            if stop is not None:
                if stop.wait(min(wait, 0.1)):
                    return False
            else:
                time.sleep(min(wait, 0.1))
