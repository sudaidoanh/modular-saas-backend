from __future__ import annotations

from pathlib import Path
from typing import Literal

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, text

from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.infrastructure.db.company_ddl import assert_safe_schema_name

_REPO_ROOT = Path(__file__).resolve().parents[4]
_ALEMBIC_INI_PATH = _REPO_ROOT / "alembic.ini"
_ALEMBIC_SCRIPT_DIR = _REPO_ROOT / "alembic"


def _validate_target_schema(scope: Literal["control", "company"], schema_name: str | None) -> str:
    if scope == "control":
        if schema_name is not None and schema_name.strip() != "public":
            raise ValueError(
                f"Control scope only targets 'public', got schema_name={schema_name!r}"
            )
        return "public"
    if scope == "company":
        if not schema_name:
            raise ValueError("Company scope requires a valid schema_name")
        return assert_safe_schema_name(schema_name.strip())
    raise ValueError(f"Unsupported Alembic scope: {scope!r}")


def build_alembic_config(
    scope: Literal["control", "company"],
    schema_name: str | None = None,
    conn: Connection | None = None,
) -> Config:
    """Build a scoped Alembic Config bound to repo alembic.ini and optional active Connection."""
    safe_schema = _validate_target_schema(scope, schema_name)
    cfg = Config(str(_ALEMBIC_INI_PATH))
    cfg.set_main_option("script_location", str(_ALEMBIC_SCRIPT_DIR))
    cfg.attributes["scope"] = scope
    cfg.attributes["schema_name"] = safe_schema
    cfg.attributes["target_schema"] = safe_schema
    if conn is not None:
        cfg.attributes["connection"] = conn
    return cfg


def upgrade_control_plane(conn: Connection, target: str = "control@head") -> None:
    """Run control-plane Alembic migrations on the active msb_admin connection."""
    cfg = build_alembic_config(scope="control", schema_name="public", conn=conn)
    command.upgrade(cfg, target)


def upgrade_company_core(
    conn: Connection,
    schema_name: str,
    target: str = "company@head",
) -> None:
    """Run company core Alembic migrations on the active msb_owner connection."""
    safe_schema = assert_safe_schema_name(schema_name)
    cfg = build_alembic_config(scope="company", schema_name=safe_schema, conn=conn)
    command.upgrade(cfg, target)


def upgrade_company_module(
    conn: Connection,
    schema_name: str,
    module_key: ModuleKey,
) -> None:
    """Run a single module branch's Alembic migrations on the active msb_owner connection."""
    safe_schema = assert_safe_schema_name(schema_name)
    cfg = build_alembic_config(scope="company", schema_name=safe_schema, conn=conn)
    command.upgrade(cfg, f"module_{module_key.value}@head")


def downgrade_schema(
    conn: Connection,
    scope: Literal["control", "company"],
    target: str,
    schema_name: str | None = None,
) -> None:
    """Run an Alembic downgrade against control or company schema on the active connection."""
    cfg = build_alembic_config(scope=scope, schema_name=schema_name, conn=conn)
    command.downgrade(cfg, target)


def get_alembic_revisions(conn: Connection, schema_name: str) -> list[str]:
    """Read applied Alembic revision IDs from `{schema_name}.alembic_version` if present."""
    clean_schema = schema_name.strip()
    safe_schema = "public" if clean_schema == "public" else assert_safe_schema_name(clean_schema)
    table_ref = f"{safe_schema}.alembic_version"
    exists = (
        conn.execute(
            text("SELECT to_regclass(:tbl)"),
            {"tbl": table_ref},
        ).scalar_one()
        is not None
    )
    if not exists:
        return []
    rows = (
        conn.execute(text(f"SELECT version_num FROM {table_ref} ORDER BY version_num ASC"))
        .scalars()
        .all()
    )
    return [str(v) for v in rows]


def list_alembic_heads() -> dict[str, str]:
    """Return a deterministic mapping of Alembic branch label -> head revision ID."""
    cfg = build_alembic_config(scope="control", schema_name="public")
    script = ScriptDirectory.from_config(cfg)
    heads: dict[str, str] = {}
    for rev in script.get_revisions(script.get_heads()):
        if rev is None:
            continue
        labels = sorted(rev.branch_labels) if rev.branch_labels else [rev.revision]
        for label in labels:
            heads[str(label)] = str(rev.revision)
    return dict(sorted(heads.items()))
