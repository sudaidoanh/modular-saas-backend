from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.pool import NullPool

from app.shared_kernel.domain.constants import APP_RUNTIME_ROLE, DB_OWNER_ROLE
from app.shared_kernel.domain.exceptions import TenantIsolationError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.company_ddl import assert_safe_schema_name
from app.shared_kernel.infrastructure.db.engine import (
    get_admin_engine,
    get_app_engine,
    get_app_read_engine,
    get_owner_engine,
    get_owner_read_engine,
)

logger = logging.getLogger(__name__)
_ADVISORY_THREAD_LOCKS = threading.local()


def narrow_connection(conn: TransactionHandle | None) -> Connection | None:
    """Narrow an opaque TransactionHandle to a SQLAlchemy Connection fail-closed."""
    if conn is None:
        return None
    if isinstance(conn, Connection):
        return conn
    raise TypeError(f"Expected SQLAlchemy Connection, got {type(conn).__name__}")


def _held_advisory_locks() -> dict[str, int]:
    held: dict[str, int] | None = getattr(_ADVISORY_THREAD_LOCKS, "held", None)
    if held is None:
        held = {}
        _ADVISORY_THREAD_LOCKS.held = held
    return held


def _flush_pending_cache_invalidations(pending: list[tuple[str, str, str]]) -> None:
    if not pending:
        return
    from app.shared_kernel.infrastructure.cache.cache_service import flush_cache_invalidations

    try:
        flush_cache_invalidations(pending)
    except Exception:
        logger.warning("Post-commit cache invalidation failed", exc_info=True)


@contextmanager
def admin_transaction() -> Iterator[Connection]:
    """Control-plane & DDL transaction (msb_admin). Never use for runtime company queries."""
    pending_cache_invalidations: list[tuple[str, str, str]] = []
    with get_admin_engine().begin() as conn:
        conn.info["pending_cache_invalidations"] = pending_cache_invalidations
        try:
            yield conn
        finally:
            conn.info.pop("pending_cache_invalidations", None)
    _flush_pending_cache_invalidations(pending_cache_invalidations)


@contextmanager
def owner_transaction() -> Iterator[Connection]:
    """Fail-closed DB-owner transaction (msb_owner) for tenant DDL, retention & billing workers."""
    pending_cache_invalidations: list[tuple[str, str, str]] = []
    with get_owner_engine().begin() as conn:
        db_user = str(conn.execute(text("SELECT current_user")).scalar_one())
        if db_user != DB_OWNER_ROLE:
            raise TenantIsolationError(f"Fail-closed: expected role {DB_OWNER_ROLE}, got {db_user}")
        conn.info["pending_cache_invalidations"] = pending_cache_invalidations
        try:
            yield conn
        finally:
            conn.info.pop("pending_cache_invalidations", None)
    _flush_pending_cache_invalidations(pending_cache_invalidations)


@contextmanager
def owner_advisory_lock(
    lock_name: str,
    *,
    blocking: bool = False,
    timeout_seconds: float = 60.0,
    reentrant: bool = False,
) -> Iterator[bool]:
    """Acquire a 64-bit PostgreSQL advisory lock on an isolated non-pooled msb_owner connection.

    Uses a dedicated ``NullPool`` connection so waiting callers never starve the main
    ``msb_owner`` connection pool.

    When ``blocking=False`` (default), tries once via ``pg_try_advisory_lock`` and yields False
    if another connection holds the lock.
    When ``blocking=True``, polls ``pg_try_advisory_lock`` up to ``timeout_seconds`` before
    raising ``TimeoutError``.
    When ``reentrant=True``, nested acquisitions of the same lock name on the same thread
    succeed immediately instead of contending with the outer session.
    """
    held = _held_advisory_locks()
    depth = held.get(lock_name, 0)
    if reentrant and depth > 0:
        held[lock_name] = depth + 1
        try:
            yield True
        finally:
            held[lock_name] = depth
        return

    engine = create_engine(get_settings().owner_database_url, poolclass=NullPool, future=True)
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            db_user = str(conn.execute(text("SELECT current_user")).scalar_one())
            if db_user != DB_OWNER_ROLE:
                raise TenantIsolationError(
                    f"Fail-closed: expected role {DB_OWNER_ROLE}, got {db_user}"
                )
            acquired = False
            deadline = time.monotonic() + max(0.0, float(timeout_seconds))
            while True:
                acquired = bool(
                    conn.execute(
                        text("SELECT pg_try_advisory_lock(hashtextextended(:lock_name, 0))"),
                        {"lock_name": lock_name},
                    ).scalar_one()
                )
                if acquired or not blocking:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out after {timeout_seconds}s waiting for advisory lock "
                        f"'{lock_name}'"
                    )
                time.sleep(0.02)

            if acquired:
                held[lock_name] = depth + 1
            try:
                yield acquired
            finally:
                if acquired:
                    if depth == 0:
                        held.pop(lock_name, None)
                    else:
                        held[lock_name] = depth
                    with contextlib.suppress(Exception):
                        conn.execute(
                            text("SELECT pg_advisory_unlock(hashtextextended(:lock_name, 0))"),
                            {"lock_name": lock_name},
                        )
    finally:
        engine.dispose()


@contextmanager
def owner_company_read_session(company_ctx: CompanyContext) -> Iterator[Connection]:
    """Fail-closed read-only company transaction executed by msb_owner (routed to read engine)."""
    safe_schema = assert_safe_schema_name(company_ctx.schema_name)

    with get_owner_read_engine().begin() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text(f"SET LOCAL search_path TO {safe_schema}, public"))
        conn.execute(
            text("SELECT set_config('app.current_company_id', :cid, true)"),
            {"cid": str(company_ctx.company_id)},
        )

        row = conn.execute(
            text(
                "SELECT current_user, current_setting('search_path'), "
                "current_setting('app.current_company_id', true), "
                "current_setting('transaction_read_only')"
            )
        ).one()
        db_user, active_path, active_cid, tx_ro = (
            str(row[0]),
            str(row[1]),
            str(row[2]),
            str(row[3]).lower(),
        )
        first_schema = active_path.split(",")[0].strip().strip('"')

        if db_user != DB_OWNER_ROLE:
            raise TenantIsolationError(f"Fail-closed: expected role {DB_OWNER_ROLE}, got {db_user}")
        if first_schema != safe_schema:
            raise TenantIsolationError(
                f"Fail-closed: search_path mismatch ({active_path} != {safe_schema})"
            )
        if active_cid != str(company_ctx.company_id):
            raise TenantIsolationError(
                f"Fail-closed: app.current_company_id mismatch ({active_cid})"
            )
        if tx_ro != "on":
            raise TenantIsolationError(
                f"Fail-closed: expected transaction_read_only='on', got {tx_ro!r}"
            )

        translated_conn = conn.execution_options(schema_translate_map={"tenant": safe_schema})
        yield translated_conn


@contextmanager
def control_session() -> Iterator[Connection]:
    """Public schema write transaction using restricted app_runtime role on primary."""
    pending_cache_invalidations: list[tuple[str, str, str]] = []
    with get_app_engine().begin() as conn:
        conn.execute(text("SET LOCAL search_path TO public"))
        conn.info["pending_cache_invalidations"] = pending_cache_invalidations
        try:
            yield conn
        finally:
            conn.info.pop("pending_cache_invalidations", None)
    _flush_pending_cache_invalidations(pending_cache_invalidations)


@contextmanager
def control_read_session() -> Iterator[Connection]:
    """Fail-closed read-only public schema transaction routed to app read engine."""
    with get_app_read_engine().begin() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL search_path TO public"))

        row = conn.execute(
            text("SELECT current_user, current_setting('transaction_read_only')")
        ).one()
        db_user, tx_ro = str(row[0]), str(row[1]).lower()

        if db_user != APP_RUNTIME_ROLE:
            raise TenantIsolationError(
                f"Fail-closed: expected role {APP_RUNTIME_ROLE}, got {db_user}"
            )
        if tx_ro != "on":
            raise TenantIsolationError(
                f"Fail-closed: expected transaction_read_only='on', got {tx_ro!r}"
            )

        yield conn


@contextmanager
def company_read_only_session(company_ctx: CompanyContext) -> Iterator[Connection]:
    """Fail-closed read-only company transaction (SET TRANSACTION READ ONLY + FORCE RLS)."""
    safe_schema = assert_safe_schema_name(company_ctx.schema_name)

    with get_app_read_engine().begin() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text(f"SET LOCAL search_path TO {safe_schema}, public"))
        conn.execute(
            text("SELECT set_config('app.current_company_id', :cid, true)"),
            {"cid": str(company_ctx.company_id)},
        )

        row = conn.execute(
            text(
                "SELECT current_user, current_setting('search_path'), "
                "current_setting('app.current_company_id', true), "
                "current_setting('transaction_read_only')"
            )
        ).one()
        db_user, active_path, active_cid, tx_ro = (
            str(row[0]),
            str(row[1]),
            str(row[2]),
            str(row[3]).lower(),
        )
        first_schema = active_path.split(",")[0].strip().strip('"')

        if db_user != APP_RUNTIME_ROLE:
            raise TenantIsolationError(
                f"Fail-closed: expected role {APP_RUNTIME_ROLE}, got {db_user}"
            )
        if first_schema != safe_schema:
            raise TenantIsolationError(
                f"Fail-closed: search_path mismatch ({active_path} != {safe_schema})"
            )
        if active_cid != str(company_ctx.company_id):
            raise TenantIsolationError(
                f"Fail-closed: app.current_company_id mismatch ({active_cid})"
            )
        if tx_ro != "on":
            raise TenantIsolationError(
                f"Fail-closed: expected transaction_read_only='on', got {tx_ro!r}"
            )

        translated_conn = conn.execution_options(schema_translate_map={"tenant": safe_schema})
        yield translated_conn


@contextmanager
def company_session(company_ctx: CompanyContext) -> Iterator[Connection]:
    """Fail-closed 3-layer isolated company transaction (schema-per-company + FORCE RLS)."""
    safe_schema = assert_safe_schema_name(company_ctx.schema_name)
    pending_dispatches: list[tuple[str, str]] = []
    pending_cache_invalidations: list[tuple[str, str, str]] = []

    with get_app_engine().begin() as conn:
        conn.execute(text(f"SET LOCAL search_path TO {safe_schema}, public"))
        conn.execute(
            text("SELECT set_config('app.current_company_id', :cid, true)"),
            {"cid": str(company_ctx.company_id)},
        )

        row = conn.execute(
            text(
                "SELECT current_user, current_setting('search_path'), "
                "current_setting('app.current_company_id', true)"
            )
        ).one()
        db_user, active_path, active_cid = str(row[0]), str(row[1]), str(row[2])
        first_schema = active_path.split(",")[0].strip().strip('"')

        if db_user != APP_RUNTIME_ROLE:
            raise TenantIsolationError(
                f"Fail-closed: expected role {APP_RUNTIME_ROLE}, got {db_user}"
            )
        if first_schema != safe_schema:
            raise TenantIsolationError(
                f"Fail-closed: search_path mismatch ({active_path} != {safe_schema})"
            )
        if active_cid != str(company_ctx.company_id):
            raise TenantIsolationError(
                f"Fail-closed: app.current_company_id mismatch ({active_cid})"
            )

        translated_conn = conn.execution_options(schema_translate_map={"tenant": safe_schema})
        translated_conn.info["pending_outbox_dispatches"] = pending_dispatches
        translated_conn.info["pending_cache_invalidations"] = pending_cache_invalidations
        try:
            yield translated_conn
        finally:
            translated_conn.info.pop("pending_outbox_dispatches", None)
            translated_conn.info.pop("pending_cache_invalidations", None)

    _flush_pending_cache_invalidations(pending_cache_invalidations)

    if pending_dispatches:
        from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import (
            dynamic_outbox_queue,
        )

        for company_slug, event_id in pending_dispatches:
            try:
                dynamic_outbox_queue.dispatch_if_enabled(company_slug, event_id)
            except Exception:
                logger.warning(
                    "Post-commit outbox dispatch failed for company=%s event=%s",
                    company_slug,
                    event_id,
                    exc_info=True,
                )
