from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque


class SlidingWindowRateLimiter:
    """Thread-safe bounded-memory in-memory sliding-window rate limiter keyed by (bucket, key)."""

    def __init__(self, max_keys: int = 10_000) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1")
        self._max_keys = max_keys
        self._prune_interval = max(64, max_keys // 10)
        self._ops_since_prune = 0
        self._lock = threading.Lock()
        self._windows: OrderedDict[tuple[str, str], tuple[deque[float], int]] = OrderedDict()

    def _prune_expired_locked(self, now: float) -> None:
        expired_keys: list[tuple[str, str]] = []
        for composite, (dq, win_sec) in self._windows.items():
            cutoff = now - win_sec
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if not dq:
                expired_keys.append(composite)
        for composite in expired_keys:
            self._windows.pop(composite, None)
        self._ops_since_prune = 0

    @property
    def tracked_key_count(self) -> int:
        with self._lock:
            return len(self._windows)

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
            self._ops_since_prune += 1
            pruned = False
            if self._ops_since_prune >= self._prune_interval:
                self._prune_expired_locked(now)
                pruned = True

            entry = self._windows.get(composite)
            if entry is not None:
                dq, _ = entry
                while dq and dq[0] <= cutoff:
                    dq.popleft()
                if len(dq) >= limit:
                    self._windows.move_to_end(composite)
                    retry_after = max(1, math.ceil(dq[0] + window_seconds - now))
                    return False, retry_after
                dq.append(now)
                self._windows[composite] = (dq, window_seconds)
                self._windows.move_to_end(composite)
                return True, 0

            if len(self._windows) >= self._max_keys and not pruned:
                self._prune_expired_locked(now)

            while len(self._windows) >= self._max_keys and self._windows:
                self._windows.popitem(last=False)

            dq = deque([now])
            self._windows[composite] = (dq, window_seconds)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._windows.clear()
            self._ops_since_prune = 0


security_rate_limiter = SlidingWindowRateLimiter()
