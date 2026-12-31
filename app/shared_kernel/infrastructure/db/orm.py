from __future__ import annotations

from sqlalchemy import Connection, MetaData
from sqlalchemy.orm import DeclarativeBase, Session


class ControlBase(DeclarativeBase):
    """SQLAlchemy 2.0 ORM base for control-plane tables pinned to schema 'public'."""

    metadata = MetaData(schema="public")


class TenantBase(DeclarativeBase):
    """SQLAlchemy 2.0 ORM base for tenant-plane tables using sentinel schema 'tenant'.

    Every company transaction translates 'tenant' -> safe company schema via
    ``conn.execution_options(schema_translate_map={"tenant": safe_schema})``.
    """

    metadata = MetaData(schema="tenant")


def orm_session(conn: Connection) -> Session:
    """Create a short-lived ORM Session bound to an active isolated Connection."""
    return Session(bind=conn, autoflush=False, expire_on_commit=False)
