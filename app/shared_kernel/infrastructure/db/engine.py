from __future__ import annotations

from functools import lru_cache
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.pool import QueuePool

from app.shared_kernel.infrastructure.config import get_settings


def _build_engine(url: str, *, pool_size: int, max_overflow: int) -> Engine:
    settings = get_settings()
    return create_engine(
        url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
        pool_pre_ping=settings.db_pool_pre_ping,
        future=True,
        connect_args={"prepare_threshold": None},
    )


def _has_distinct_replica(replica_url: str | None, primary_url: str) -> bool:
    if not replica_url:
        return False
    cleaned = replica_url.strip()
    return bool(cleaned) and cleaned != primary_url.strip()


@lru_cache
def get_admin_engine() -> Engine:
    """Admin role (msb_admin) strictly for control-plane bootstrap & schema DDL."""
    settings = get_settings()
    return _build_engine(
        settings.admin_database_url,
        pool_size=settings.db_admin_pool_size,
        max_overflow=settings.db_admin_max_overflow,
    )


@lru_cache
def get_owner_engine() -> Engine:
    """Dedicated DB-owner role (msb_owner, NOSUPERUSER NOBYPASSRLS) for schema DDL & workers."""
    settings = get_settings()
    return _build_engine(
        settings.owner_database_url,
        pool_size=settings.db_owner_pool_size,
        max_overflow=settings.db_owner_max_overflow,
    )


@lru_cache
def get_owner_read_engine() -> Engine:
    """Read-replica DB-owner engine; seamlessly reuses primary owner engine when unset."""
    settings = get_settings()
    if _has_distinct_replica(settings.owner_read_database_url, settings.owner_database_url):
        assert settings.owner_read_database_url is not None
        return _build_engine(
            settings.owner_read_database_url.strip(),
            pool_size=settings.db_owner_pool_size,
            max_overflow=settings.db_owner_max_overflow,
        )
    return get_owner_engine()


@lru_cache
def get_app_engine() -> Engine:
    """Restricted runtime role (app_runtime, NOSUPERUSER NOBYPASSRLS) for tenant queries."""
    settings = get_settings()
    return _build_engine(
        settings.app_database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )


@lru_cache
def get_app_read_engine() -> Engine:
    """Read-replica app_runtime engine; seamlessly reuses primary app engine when unset."""
    settings = get_settings()
    if _has_distinct_replica(settings.app_read_database_url, settings.app_database_url):
        assert settings.app_read_database_url is not None
        return _build_engine(
            settings.app_read_database_url.strip(),
            pool_size=settings.db_read_pool_size,
            max_overflow=settings.db_read_max_overflow,
        )
    return get_app_engine()


def clear_engine_caches() -> None:
    """Dispose cached engines and clear lru_cache on all engine getters and get_settings."""
    getters = (
        get_app_read_engine,
        get_app_engine,
        get_owner_read_engine,
        get_owner_engine,
        get_admin_engine,
    )
    disposed: set[int] = set()
    for getter in getters:
        if getter.cache_info().currsize > 0:
            try:
                eng = getter()
                if id(eng) not in disposed:
                    eng.dispose()
                    disposed.add(id(eng))
            except Exception:
                pass
        getter.cache_clear()
    get_settings.cache_clear()


def _pool_snapshot(engine: Engine, *, max_overflow: int, replica_enabled: bool) -> dict[str, Any]:
    pool = engine.pool
    if isinstance(pool, QueuePool):
        return {
            "pool_size": pool.size(),
            "max_overflow": max_overflow,
            "checked_in": pool.checkedin(),
            "checked_out": pool.checkedout(),
            "overflow": pool.overflow(),
            "replica_enabled": replica_enabled,
        }
    return {
        "pool_size": 0,
        "max_overflow": max_overflow,
        "checked_in": 0,
        "checked_out": 0,
        "overflow": 0,
        "replica_enabled": replica_enabled,
    }


def get_pool_metrics() -> dict[str, Any]:
    """Return live QueuePool metrics across primary, replica, owner, and admin engines."""
    settings = get_settings()
    app_write = get_app_engine()
    app_read = get_app_read_engine()
    owner_write = get_owner_engine()
    owner_read = get_owner_read_engine()
    admin = get_admin_engine()

    app_replica_enabled = app_read is not app_write
    owner_replica_enabled = owner_read is not owner_write

    return {
        "app_write": _pool_snapshot(
            app_write,
            max_overflow=settings.db_max_overflow,
            replica_enabled=False,
        ),
        "app_read": _pool_snapshot(
            app_read,
            max_overflow=(
                settings.db_read_max_overflow if app_replica_enabled else settings.db_max_overflow
            ),
            replica_enabled=app_replica_enabled,
        ),
        "owner_write": _pool_snapshot(
            owner_write,
            max_overflow=settings.db_owner_max_overflow,
            replica_enabled=False,
        ),
        "owner_read": _pool_snapshot(
            owner_read,
            max_overflow=settings.db_owner_max_overflow,
            replica_enabled=owner_replica_enabled,
        ),
        "admin": _pool_snapshot(
            admin,
            max_overflow=settings.db_admin_max_overflow,
            replica_enabled=False,
        ),
    }
