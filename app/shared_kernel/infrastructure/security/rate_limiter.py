from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections import OrderedDict, deque
from typing import Any
from uuid import uuid4

from app.shared_kernel.infrastructure.cache.redis_client import get_redis_client
from app.shared_kernel.infrastructure.config import get_settings

logger = logging.getLogger(__name__)

_SAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9._:@-]+")

_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

local cutoff = now_ms - window_ms
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after = math.ceil(window_ms / 1000)
    if oldest and #oldest >= 2 then
        local oldest_score = tonumber(oldest[2])
        local remaining_ms = (oldest_score + window_ms) - now_ms
        retry_after = math.max(1, math.ceil(remaining_ms / 1000))
    end
    return {0, retry_after}
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms + 1000)
return {1, 0}
""".strip()


def _sanitize(raw: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", raw.strip())
    return cleaned or "default"


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter with atomic Redis Lua backend & memory fallback."""

    def __init__(self, max_keys: int = 10_000) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1")
        self._max_keys = max_keys
        self._prune_interval = max(64, max_keys // 10)
        self._ops_since_prune = 0
        self._lock = threading.Lock()
        self._windows: OrderedDict[tuple[str, str], tuple[deque[float], int]] = OrderedDict()
        self._script_client_id: int | None = None
        self._lua_script: Any = None

    @property
    def backend_name(self) -> str:
        return "redis" if get_redis_client() is not None else "memory"

    @staticmethod
    def _redis_prefix() -> str:
        return f"{_sanitize(get_settings().redis_key_prefix or 'msb')}:ratelimit"

    @classmethod
    def _redis_key(cls, bucket: str, key: str) -> str:
        return f"{cls._redis_prefix()}:{_sanitize(bucket)}:{_sanitize(key)}"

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

    def _record_local_shadow(
        self,
        composite: tuple[str, str],
        now: float,
        window_seconds: int,
    ) -> None:
        cutoff = now - window_seconds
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
                dq.append(now)
                self._windows[composite] = (dq, window_seconds)
                self._windows.move_to_end(composite)
                return

            if len(self._windows) >= self._max_keys and not pruned:
                self._prune_expired_locked(now)

            while len(self._windows) >= self._max_keys and self._windows:
                self._windows.popitem(last=False)

            self._windows[composite] = (deque([now]), window_seconds)

    def _check_and_record_memory(
        self,
        bucket: str,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> tuple[bool, int]:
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

    def _get_lua_script(self, client: Any) -> Any:
        client_id = id(client)
        with self._lock:
            if self._lua_script is None or self._script_client_id != client_id:
                self._lua_script = client.register_script(_SLIDING_WINDOW_LUA)
                self._script_client_id = client_id
            return self._lua_script

    def _check_and_record_redis(
        self,
        client: Any,
        bucket: str,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> tuple[bool, int]:
        now_ms = int(time.time() * 1000)
        window_ms = max(1, int(window_seconds)) * 1000
        member = f"{now_ms}:{uuid4().hex[:12]}"
        redis_key = self._redis_key(bucket, key)
        script = self._get_lua_script(client)
        raw_result: Any = script(
            keys=[redis_key],
            args=[now_ms, window_ms, int(limit), member],
        )
        allowed = bool(int(raw_result[0]))
        retry_after = int(raw_result[1])
        return allowed, retry_after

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

        client = get_redis_client()
        if client is not None:
            try:
                allowed, retry_after = self._check_and_record_redis(
                    client, bucket, key, limit, window_seconds
                )
                if allowed:
                    self._record_local_shadow((bucket, key), time.monotonic(), window_seconds)
                return allowed, retry_after
            except Exception:
                logger.debug(
                    "Redis rate limiter failed for bucket=%s; falling back to memory",
                    bucket,
                    exc_info=True,
                )

        return self._check_and_record_memory(bucket, key, limit, window_seconds)

    def reset(self) -> None:
        with self._lock:
            self._windows.clear()
            self._ops_since_prune = 0
            self._lua_script = None
            self._script_client_id = None

        client = get_redis_client()
        if client is None:
            return

        pattern = f"{self._redis_prefix()}:*"
        try:
            cursor = 0
            while True:
                next_cursor, batch = client.scan(cursor=cursor, match=pattern, count=200)
                if batch:
                    client.delete(*batch)
                cursor = int(next_cursor)
                if cursor == 0:
                    break
        except Exception:
            logger.debug("Redis rate limiter reset SCAN failed", exc_info=True)


security_rate_limiter = SlidingWindowRateLimiter()
