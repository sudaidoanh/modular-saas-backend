from __future__ import annotations

import math
import threading
import time
from collections import deque


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by (bucket, key)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._windows: dict[tuple[str, str], deque[float]] = {}

    def check_and_record(
        self,
        bucket: str,
        key: str,
        limit: int,
        window_seconds: int = 60,
    ) -> tuple[bool, int]:
        if limit <= 0:
            return False, max(1, int(window_seconds))

        now = time.monotonic()
        cutoff = now - window_seconds
        composite = (bucket, key)

        with self._lock:
            dq = self._windows.setdefault(composite, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= limit:
                retry_after = max(1, math.ceil(dq[0] + window_seconds - now))
                return False, retry_after

            dq.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._windows.clear()


security_rate_limiter = SlidingWindowRateLimiter()
