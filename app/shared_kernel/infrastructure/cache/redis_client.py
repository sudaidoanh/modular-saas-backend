from __future__ import annotations

import contextlib
import logging
import threading

import redis

from app.shared_kernel.infrastructure.config import Settings, get_settings

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_redis_pool: redis.ConnectionPool | None = None
_redis_client: redis.Redis | None = None
_configured_url: str | None = None


def is_redis_configured() -> bool:
    """Return True when REDIS_URL is configured to a non-empty value."""
    return bool((get_settings().redis_url or "").strip())


def get_redis_client() -> redis.Redis | None:
    """Return thread-safe singleton Redis client, or None when REDIS_URL is unset."""
    global _redis_pool, _redis_client, _configured_url

    settings = get_settings()
    raw_url = (settings.redis_url or "").strip()
    if not raw_url:
        return None

    client = _redis_client
    if client is not None and _configured_url == raw_url:
        return client

    with _lock:
        if _redis_client is not None and _configured_url == raw_url:
            return _redis_client

        if _redis_client is not None:
            with contextlib.suppress(Exception):
                _redis_client.close()
        if _redis_pool is not None:
            with contextlib.suppress(Exception):
                _redis_pool.disconnect()

        try:
            pool = redis.ConnectionPool.from_url(
                raw_url,
                max_connections=max(1, int(settings.redis_max_connections)),
                socket_timeout=float(settings.redis_socket_timeout_seconds),
                socket_connect_timeout=float(settings.redis_socket_timeout_seconds),
                decode_responses=True,
                health_check_interval=30,
            )
            _redis_pool = pool
            _redis_client = redis.Redis(connection_pool=pool)
            _configured_url = raw_url
            return _redis_client
        except Exception:
            logger.warning("Failed to initialize Redis client pool", exc_info=True)
            _redis_pool = None
            _redis_client = None
            _configured_url = None
            return None


def create_redis_client_for_settings(settings: Settings) -> redis.Redis | None:
    """Return a Redis client bound to ``settings.redis_url``, or None if unset/invalid.

    Reuses the process-wide singleton pool when ``settings.redis_url`` matches the active
    global settings URL; otherwise creates an isolated client honoring ``settings``.
    """
    raw_url = (settings.redis_url or "").strip()
    if not raw_url:
        return None

    global_url = (get_settings().redis_url or "").strip()
    if raw_url == global_url:
        return get_redis_client()

    try:
        pool = redis.ConnectionPool.from_url(
            raw_url,
            max_connections=max(1, int(settings.redis_max_connections)),
            socket_timeout=float(settings.redis_socket_timeout_seconds),
            socket_connect_timeout=float(settings.redis_socket_timeout_seconds),
            decode_responses=True,
            health_check_interval=30,
        )
        return redis.Redis(connection_pool=pool)
    except Exception:
        logger.warning("Failed to initialize Redis client for explicit settings", exc_info=True)
        return None


def ping_redis() -> bool:
    """Return True if Redis is configured and responds to PING; False otherwise."""
    client = get_redis_client()
    if client is None:
        return False
    try:
        return bool(client.ping())
    except Exception:
        logger.debug("Redis PING failed", exc_info=True)
        return False


def clear_redis_client() -> None:
    """Close Redis pool, reset singleton client, and clear cached settings (for tests/reload)."""
    global _redis_pool, _redis_client, _configured_url
    with _lock:
        if _redis_client is not None:
            with contextlib.suppress(Exception):
                _redis_client.close()
        if _redis_pool is not None:
            with contextlib.suppress(Exception):
                _redis_pool.disconnect()
        _redis_client = None
        _redis_pool = None
        _configured_url = None
    get_settings.cache_clear()
