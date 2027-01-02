from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.pool import NullPool

from app.shared_kernel.domain.constants import APP_RUNTIME_ROLE, DB_OWNER_ROLE
from app.shared_kernel.domain.exceptions import TenantIsolationError
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.company_ddl import assert_safe_schema_name

config = context.config

if config.config_file_name is not None and "connection" not in config.attributes:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _resolve_scope_and_schema() -> tuple[str, str]:
    x_args = context.get_x_argument(as_dictionary=True)
    raw_schema = x_args.get("schema") or config.attributes.get("schema_name")
    raw_scope = x_args.get("scope") or config.attributes.get("scope")

    if raw_scope is None:
        scope = "company" if raw_schema else "control"
    else:
        scope = str(raw_scope).strip().lower()

    if scope == "control":
        if raw_schema and str(raw_schema).strip() != "public":
            raise ValueError(f"Control scope only targets 'public', got schema={raw_schema!r}")
        return "control", "public"

    if scope == "company":
        if not raw_schema:
            raise ValueError("Company scope requires schema_name (-x schema=<company_schema>)")
        safe_schema = assert_safe_schema_name(str(raw_schema).strip())
        return "company", safe_schema

    raise ValueError(f"Unsupported Alembic scope: {scope!r} (expected 'control' or 'company')")


def _database_url_for_scope(scope: str) -> str:
    settings = get_settings()
    if scope == "control":
        return settings.admin_database_url
    return settings.owner_database_url


def _harden_version_table_privileges(conn: Connection, scope: str, target_schema: str) -> None:
    version_table_ref = f"{target_schema}.alembic_version"
    exists = (
        conn.execute(
            text("SELECT to_regclass(:tbl)"),
            {"tbl": version_table_ref},
        ).scalar_one()
        is not None
    )
    if not exists:
        return

    all_privs = "SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER"
    needs_revoke = bool(
        conn.execute(
            text(
                "SELECT has_table_privilege('public', :tbl, :privs) "
                "OR has_table_privilege(:app_role, :tbl, :privs)"
            ),
            {"tbl": version_table_ref, "app_role": APP_RUNTIME_ROLE, "privs": all_privs},
        ).scalar_one()
    )
    if needs_revoke:
        conn.execute(
            text(f"REVOKE ALL ON TABLE {version_table_ref} FROM PUBLIC, {APP_RUNTIME_ROLE}")
        )
    if scope == "control":
        has_owner_select = bool(
            conn.execute(
                text("SELECT has_table_privilege(:owner_role, :tbl, 'SELECT')"),
                {"owner_role": DB_OWNER_ROLE, "tbl": version_table_ref},
            ).scalar_one()
        )
        if not has_owner_select:
            conn.execute(text(f"GRANT SELECT ON TABLE {version_table_ref} TO {DB_OWNER_ROLE}"))


def _run_online_with_connection(conn: Connection, scope: str, target_schema: str) -> None:
    if scope == "company":
        db_user = str(conn.execute(text("SELECT current_user")).scalar_one())
        if db_user != DB_OWNER_ROLE:
            raise TenantIsolationError(
                f"Fail-closed: company Alembic migrations require role {DB_OWNER_ROLE}, "
                f"got {db_user}"
            )
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {target_schema}"))
        conn.execute(text(f"SET LOCAL search_path TO {target_schema}, public"))
    else:
        conn.execute(text("SET LOCAL search_path TO public"))

    config.attributes["target_schema"] = target_schema

    context.configure(
        connection=conn,
        target_metadata=None,
        version_table="alembic_version",
        version_table_schema=target_schema,
        include_schemas=True,
    )

    with context.begin_transaction():
        context.run_migrations()

    _harden_version_table_privileges(conn, scope, target_schema)
    conn.execute(text("SET LOCAL search_path TO public"))


def run_migrations_offline() -> None:
    scope, target_schema = _resolve_scope_and_schema()
    config.attributes["target_schema"] = target_schema

    context.configure(
        url=_database_url_for_scope(scope),
        target_metadata=None,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table="alembic_version",
        version_table_schema=target_schema,
        include_schemas=True,
    )

    with context.begin_transaction():
        if scope == "company":
            context.execute(f"CREATE SCHEMA IF NOT EXISTS {target_schema}")
            context.execute(f"SET LOCAL search_path TO {target_schema}, public")
        else:
            context.execute("SET LOCAL search_path TO public")

        context.run_migrations()

        version_table_ref = f"{target_schema}.alembic_version"
        context.execute(f"REVOKE ALL ON TABLE {version_table_ref} FROM PUBLIC, {APP_RUNTIME_ROLE}")
        if scope == "control":
            context.execute(f"GRANT SELECT ON TABLE {version_table_ref} TO {DB_OWNER_ROLE}")
        context.execute("SET LOCAL search_path TO public")


def run_migrations_online() -> None:
    scope, target_schema = _resolve_scope_and_schema()
    injected_connection = config.attributes.get("connection")

    if injected_connection is not None:
        _run_online_with_connection(injected_connection, scope, target_schema)
        return

    connectable = create_engine(
        _database_url_for_scope(scope),
        poolclass=NullPool,
        future=True,
    )
    try:
        with connectable.begin() as connection:
            _run_online_with_connection(connection, scope, target_schema)
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
