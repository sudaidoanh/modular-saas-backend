from __future__ import annotations

from functools import lru_cache

from sqlalchemy import Engine, create_engine

from app.shared_kernel.infrastructure.config import get_settings


@lru_cache
def get_admin_engine() -> Engine:
    """Admin role (msb_admin) strictly for control-plane bootstrap & schema DDL."""
    return create_engine(
        get_settings().admin_database_url,
        pool_pre_ping=True,
        future=True,
        connect_args={"prepare_threshold": None},
    )


@lru_cache
def get_owner_engine() -> Engine:
    """Dedicated DB-owner role (msb_owner, NOSUPERUSER NOBYPASSRLS) for schema DDL & workers."""
    return create_engine(
        get_settings().owner_database_url,
        pool_pre_ping=True,
        future=True,
        connect_args={"prepare_threshold": None},
    )


@lru_cache
def get_app_engine() -> Engine:
    """Restricted runtime role (app_runtime, NOSUPERUSER NOBYPASSRLS) for tenant queries."""
    return create_engine(
        get_settings().app_database_url,
        pool_pre_ping=True,
        future=True,
        connect_args={"prepare_threshold": None},
    )
