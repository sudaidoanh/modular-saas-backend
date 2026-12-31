from __future__ import annotations

import json
import logging
import re
import threading
from typing import TYPE_CHECKING, Any

from app.shared_kernel.infrastructure.cache.redis_client import get_redis_client, ping_redis
from app.shared_kernel.infrastructure.config import get_settings

if TYPE_CHECKING:
    from sqlalchemy import Connection

logger = logging.getLogger(__name__)

_SAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9._:@-]+")
_SAFE_PATTERN_RE = re.compile(r"[^a-zA-Z0-9._:@*?\[\]-]+")


def _sanitize_segment(raw: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", raw.strip())
    return cleaned or "default"


def _sanitize_pattern(raw: str) -> str:
    cleaned = _SAFE_PATTERN_RE.sub("_", raw.strip())
    return cleaned or "*"


class CacheService:
    """Fail-open Redis JSON TTL cache with SCAN-based pattern invalidation and metrics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        self._invalidations = 0
        self._errors = 0

    @staticmethod
    def _build_key(namespace: str, key: str) -> str:
        prefix = _sanitize_segment(get_settings().redis_key_prefix or "msb")
        return f"{prefix}:cache:{_sanitize_segment(namespace)}:{_sanitize_segment(key)}"

    @staticmethod
    def _build_pattern(namespace: str, pattern: str) -> str:
        prefix = _sanitize_segment(get_settings().redis_key_prefix or "msb")
        return f"{prefix}:cache:{_sanitize_segment(namespace)}:{_sanitize_pattern(pattern)}"

    def get_json(self, namespace: str, key: str) -> Any | None:
        client = get_redis_client()
        if client is None:
            return None
        full_key = self._build_key(namespace, key)
        try:
            raw = client.get(full_key)
            if raw is None:
                with self._lock:
                    self._misses += 1
                return None
            raw_text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            parsed = json.loads(raw_text)
            with self._lock:
                self._hits += 1
            return parsed
        except Exception:
            with self._lock:
                self._errors += 1
            logger.debug("Redis cache GET failed for key=%s", full_key, exc_info=True)
            return None

    def set_json(self, namespace: str, key: str, value: Any, *, ttl_seconds: int) -> bool:
        if ttl_seconds <= 0:
            return False
        client = get_redis_client()
        if client is None:
            return False
        full_key = self._build_key(namespace, key)
        try:
            payload = json.dumps(value, separators=(",", ":"), default=str)
            client.set(full_key, payload, ex=int(ttl_seconds))
            return True
        except Exception:
            with self._lock:
                self._errors += 1
            logger.debug("Redis cache SET failed for key=%s", full_key, exc_info=True)
            return False

    def delete(self, namespace: str, key: str) -> None:
        client = get_redis_client()
        if client is None:
            return
        full_key = self._build_key(namespace, key)
        try:
            client.delete(full_key)
            with self._lock:
                self._invalidations += 1
        except Exception:
            with self._lock:
                self._errors += 1
            logger.debug("Redis cache DELETE failed for key=%s", full_key, exc_info=True)

    def delete_pattern(self, namespace: str, pattern: str) -> int:
        client = get_redis_client()
        if client is None:
            return 0
        full_pattern = self._build_pattern(namespace, pattern)
        deleted = 0
        try:
            cursor = 0
            while True:
                next_cursor, batch = client.scan(cursor=cursor, match=full_pattern, count=200)
                if batch:
                    deleted += int(client.delete(*batch))
                cursor = int(next_cursor)
                if cursor == 0:
                    break
            if deleted > 0:
                with self._lock:
                    self._invalidations += deleted
            return deleted
        except Exception:
            with self._lock:
                self._errors += 1
            logger.debug(
                "Redis cache SCAN/DELETE failed for pattern=%s", full_pattern, exc_info=True
            )
            return deleted

    def get_metrics(self, *, connected: bool | None = None) -> dict[str, Any]:
        enabled = get_redis_client() is not None
        is_connected = (
            bool(connected) if connected is not None else (ping_redis() if enabled else False)
        )
        with self._lock:
            hits = self._hits
            misses = self._misses
            invalidations = self._invalidations
            errors = self._errors
        total = hits + misses
        hit_ratio_pct = round((hits / total) * 100.0, 2) if total > 0 else 0.0
        return {
            "enabled": enabled,
            "connected": is_connected,
            "hits": hits,
            "misses": misses,
            "hit_ratio_pct": hit_ratio_pct,
            "invalidations": invalidations,
            "errors": errors,
        }

    def reset_metrics(self) -> None:
        with self._lock:
            self._hits = 0
            self._misses = 0
            self._invalidations = 0
            self._errors = 0


cache_service = CacheService()


def flush_cache_invalidations(ops: list[tuple[str, str, str]]) -> None:
    """Execute queued cache invalidation operations safely after transaction commit."""
    for kind, namespace, key_or_pattern in ops:
        if kind == "delete":
            cache_service.delete(namespace, key_or_pattern)
        elif kind == "delete_pattern":
            cache_service.delete_pattern(namespace, key_or_pattern)


def invalidate_after_commit(
    conn: Connection | None,
    *,
    delete: tuple[str, str] | None = None,
    delete_pattern: tuple[str, str] | None = None,
) -> None:
    """Queue cache invalidation until DB commit when inside a managed transaction.

    When conn is None (standalone post-commit call), invalidates immediately.
    When conn has conn.info["pending_cache_invalidations"], appends entries so they
    execute strictly AFTER the transaction commits (and are discarded on rollback).
    """
    ops: list[tuple[str, str, str]] = []
    if delete is not None:
        ops.append(("delete", delete[0], delete[1]))
    if delete_pattern is not None:
        ops.append(("delete_pattern", delete_pattern[0], delete_pattern[1]))
    if not ops:
        return

    if conn is not None:
        conn_info = getattr(conn, "info", None)
        if isinstance(conn_info, dict):
            pending = conn_info.get("pending_cache_invalidations")
            if isinstance(pending, list):
                pending.extend(ops)
                return

    flush_cache_invalidations(ops)
