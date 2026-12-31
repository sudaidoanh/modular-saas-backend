from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import Connection, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey
from app.shared_kernel.infrastructure.db.alembic_runner import (
    get_alembic_revisions,
    list_alembic_heads,
    upgrade_company_core,
    upgrade_company_module,
    upgrade_control_plane,
)
from app.shared_kernel.infrastructure.db.company_ddl import MODULE_PROVISION_ORDER
from app.shared_kernel.infrastructure.db.models import SchemaMigrationHistoryModel
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    control_session,
    owner_advisory_lock,
    owner_transaction,
)

SCHEMA_BOOTSTRAP_ADVISORY_LOCK = "msb:schema_bootstrap"


@dataclass(frozen=True)
class MigrationStep:
    version: str
    description: str
    scope: Literal["control", "company"]


def _checksum(scope: str, version: str, description: str) -> str:
    return hashlib.sha256(f"{scope}:{version}:{description}".encode()).hexdigest()


CONTROL_MIGRATIONS: tuple[MigrationStep, ...] = (
    MigrationStep(
        version="0001_control_plane_core",
        description="Control plane plans, companies, subscriptions, billing & users",
        scope="control",
    ),
    MigrationStep(
        version="0002_customer_otp_codes",
        description="Customer portal SHA-256 single-use OTP codes",
        scope="control",
    ),
    MigrationStep(
        version="0003_schema_migration_history",
        description="Versioned multi-tenant schema migration ledger",
        scope="control",
    ),
    MigrationStep(
        version="0004_idempotency_and_security",
        description="Platform idempotency keys, control version_lock & OTP attempt tracking",
        scope="control",
    ),
    MigrationStep(
        version="0005_phase4a_modular_billing_retention",
        description=(
            "Module catalog, a-la-carte subscriptions, retention countdowns & anniversary billing"
        ),
        scope="control",
    ),
    MigrationStep(
        version="0006_phase4c_maintenance_temp_accounts",
        description="Temporary maintenance technician accounts with expiry & revocation tracking",
        scope="control",
    ),
    MigrationStep(
        version="0007_phase4c_messaging_and_support_kanban",
        description="Platform internal messaging and cross-realm support ticket Kanban tables",
        scope="control",
    ),
)

COMPANY_MIGRATIONS: tuple[MigrationStep, ...] = (
    MigrationStep(
        version="0001_company_core_15_tables",
        description="Baseline 15-table company schema with FORCE RLS",
        scope="company",
    ),
    MigrationStep(
        version="0002_finance_ops_18_tables",
        description="Order refunds, HRM payroll runs & accounting period locks",
        scope="company",
    ),
    MigrationStep(
        version="0003_inventory_20_tables",
        description="Multi-branch inventory & deadlock-safe stock transfers",
        scope="company",
    ),
    MigrationStep(
        version="0004_audit_outbox_22_tables",
        description="System-wide audit logs & transactional outbox events",
        scope="company",
    ),
    MigrationStep(
        version="0005_version_lock_and_idempotency_23_tables",
        description="Optimistic version_lock columns & tenant idempotency_keys with FORCE RLS",
        scope="company",
    ),
    MigrationStep(
        version="0006_phase3_i18n_logo_indexes",
        description=(
            "Composite filter indexes, localized translations, logo_url & storefront sidebar config"
        ),
        scope="company",
    ),
    MigrationStep(
        version="0007_phase4c_maintenance_access_requests",
        description="Maintenance access requests table with FORCE RLS for JIT read-only tracing",
        scope="company",
    ),
    MigrationStep(
        version="0008_phase4c_tenant_messages",
        description="Tenant internal messaging table with FORCE RLS",
        scope="company",
    ),
    MigrationStep(
        version="0009_portal_custom_pages",
        description="Custom storefront pages JSONB column on workspace_ui_configs",
        scope="company",
    ),
    MigrationStep(
        version="0010_tenant_kanban_board",
        description="Tenant Notion-style Kanban board tasks & comments with FORCE RLS",
        scope="company",
    ),
)


def _record_migrations(
    conn: Connection,
    target_schema: str,
    steps: tuple[MigrationStep, ...],
) -> tuple[int, int]:
    applied = 0
    skipped = 0
    executed_by_role = str(conn.execute(text("SELECT current_user")).scalar_one())
    existing_rows = (
        conn.execute(
            select(
                SchemaMigrationHistoryModel.version,
                SchemaMigrationHistoryModel.checksum,
            ).where(SchemaMigrationHistoryModel.target_schema == target_schema)
        )
        .mappings()
        .all()
    )
    existing_by_version = {str(r["version"]): str(r["checksum"]) for r in existing_rows}

    for step in steps:
        expected_checksum = _checksum(step.scope, step.version, step.description)
        if step.version in existing_by_version:
            stored_checksum = existing_by_version[step.version]
            if stored_checksum != expected_checksum:
                raise RuntimeError(
                    f"Migration checksum drift detected for {target_schema}.{step.version}"
                )
            skipped += 1
            continue

        inserted = conn.execute(
            pg_insert(SchemaMigrationHistoryModel)
            .values(
                id=uuid4(),
                target_schema=target_schema,
                version=step.version,
                description=step.description,
                checksum=expected_checksum,
                executed_by_role=executed_by_role,
            )
            .on_conflict_do_nothing(index_elements=["target_schema", "version"])
            .returning(SchemaMigrationHistoryModel.version)
        ).first()
        if inserted is not None:
            applied += 1
        else:
            stored_checksum_val = conn.execute(
                select(SchemaMigrationHistoryModel.checksum).where(
                    SchemaMigrationHistoryModel.target_schema == target_schema,
                    SchemaMigrationHistoryModel.version == step.version,
                )
            ).scalar_one_or_none()
            if stored_checksum_val is not None and str(stored_checksum_val) != expected_checksum:
                raise RuntimeError(
                    f"Migration checksum drift detected for {target_schema}.{step.version}"
                )
            skipped += 1
    return applied, skipped


def record_company_migrations(conn: Connection, schema_name: str) -> tuple[int, int]:
    """Idempotently record all company baseline migration versions for a provisioned company."""
    return _record_migrations(conn, schema_name, COMPANY_MIGRATIONS)


def record_company_module_migration(
    conn: Connection, schema_name: str, module_key: ModuleKey
) -> bool:
    """Idempotently record a per-module migration version (`module_<key>_v1`)."""
    step = MigrationStep(
        version=f"module_{module_key.value}_v1",
        description=f"Module '{module_key.value}' tables & FORCE RLS",
        scope="company",
    )
    applied, _skipped = _record_migrations(conn, schema_name, (step,))
    return applied > 0


def migrate_company_core_as_owner(schema_name: str) -> tuple[int, int]:
    """Provision core tenant tables via Alembic and record baseline migrations as msb_owner."""
    with owner_transaction() as conn:
        upgrade_company_core(conn, schema_name)
        return record_company_migrations(conn, schema_name)


def migrate_company_module_as_owner(schema_name: str, module_key: ModuleKey) -> bool:
    """Provision a single module's tables via Alembic with FORCE RLS as msb_owner."""
    with owner_transaction() as conn:
        upgrade_company_module(conn, schema_name, module_key)
        return record_company_module_migration(conn, schema_name, module_key)


def run_control_migrations() -> dict[str, Any]:
    """Apply public control-plane Alembic migrations ONLY (never touches tenant schemas)."""
    with admin_transaction() as conn:
        upgrade_control_plane(conn)
        ctrl_applied, ctrl_skipped = _record_migrations(conn, "public", CONTROL_MIGRATIONS)
        role_name = str(conn.execute(text("SELECT current_user")).scalar_one())
        alembic_revisions = get_alembic_revisions(conn, "public")

    return {
        "migration_engine": "alembic",
        "applied_count": ctrl_applied,
        "skipped_count": ctrl_skipped,
        "latest_control_version": CONTROL_MIGRATIONS[-1].version,
        "latest_company_version": COMPANY_MIGRATIONS[-1].version,
        "tenant_migrations_managed_by": DB_OWNER_ROLE,
        "schemas": [
            {
                "target_schema": "public",
                "company_slug": None,
                "status": "active",
                "applied_count": ctrl_applied,
                "skipped_count": ctrl_skipped,
                "latest_version": CONTROL_MIGRATIONS[-1].version,
                "executed_by_role": role_name,
                "alembic_revisions": alembic_revisions,
            }
        ],
    }


def _resolve_company_modules_to_migrate(
    conn: Connection, company_id: Any, fallback_enabled: list[str]
) -> list[ModuleKey]:
    mod_rows = (
        conn.execute(
            text(
                "SELECT module_code FROM public.company_module_subscriptions "
                "WHERE company_id = :cid AND status IN ('active', 'pending_deletion')"
            ),
            {"cid": company_id},
        )
        .scalars()
        .all()
    )
    raw_codes = [str(m) for m in mod_rows] if mod_rows else [str(m) for m in fallback_enabled]
    valid_set = set(raw_codes)
    return [mk for mk in MODULE_PROVISION_ORDER if mk.value in valid_set]


def run_all_migrations(*, acquire_lock: bool = True) -> dict[str, Any]:
    """Apply public control migrations (msb_admin) and tenant module schemas (msb_owner)."""
    if acquire_lock:
        with owner_advisory_lock(SCHEMA_BOOTSTRAP_ADVISORY_LOCK, blocking=True, reentrant=True):
            return run_all_migrations(acquire_lock=False)

    ctrl_res = run_control_migrations()
    total_applied = int(ctrl_res["applied_count"])
    total_skipped = int(ctrl_res["skipped_count"])
    schema_results: list[dict[str, Any]] = list(ctrl_res["schemas"])

    with owner_transaction() as conn:
        owner_role = str(conn.execute(text("SELECT current_user")).scalar_one())
        companies = (
            conn.execute(
                text(
                    "SELECT c.id, c.slug, c.schema_name, c.status, s.enabled_modules "
                    "FROM public.companies c "
                    "LEFT JOIN public.company_subscriptions s ON s.company_id = c.id "
                    "WHERE c.status <> 'purged' "
                    "ORDER BY c.created_at ASC"
                )
            )
            .mappings()
            .all()
        )
        for company in companies:
            schema_name = str(company["schema_name"])
            upgrade_company_core(conn, schema_name)
            comp_applied, comp_skipped = record_company_migrations(conn, schema_name)

            fallback_enabled = list(company["enabled_modules"] or [])
            modules_to_migrate = _resolve_company_modules_to_migrate(
                conn, company["id"], fallback_enabled
            )
            for mk in modules_to_migrate:
                upgrade_company_module(conn, schema_name, mk)
                if record_company_module_migration(conn, schema_name, mk):
                    comp_applied += 1
                else:
                    comp_skipped += 1

            alembic_revisions = get_alembic_revisions(conn, schema_name)
            total_applied += comp_applied
            total_skipped += comp_skipped
            schema_results.append(
                {
                    "target_schema": schema_name,
                    "company_slug": str(company["slug"]),
                    "status": str(company["status"]),
                    "applied_count": comp_applied,
                    "skipped_count": comp_skipped,
                    "latest_version": COMPANY_MIGRATIONS[-1].version,
                    "executed_by_role": owner_role,
                    "alembic_revisions": alembic_revisions,
                }
            )

    return {
        "migration_engine": "alembic",
        "applied_count": total_applied,
        "skipped_count": total_skipped,
        "latest_control_version": CONTROL_MIGRATIONS[-1].version,
        "latest_company_version": COMPANY_MIGRATIONS[-1].version,
        "tenant_migrations_managed_by": DB_OWNER_ROLE,
        "schemas": schema_results,
    }


def _summarize_schema_status(
    target_schema: str,
    company_slug: str | None,
    status: str,
    expected_steps: tuple[MigrationStep, ...],
    rows: list[dict[str, Any]],
    alembic_revisions: list[str],
) -> dict[str, Any]:
    expected_versions = {step.version for step in expected_steps}
    applied_versions = {str(r["version"]) for r in rows}
    matched_applied = applied_versions & expected_versions

    latest_version: str | None = None
    for step in reversed(expected_steps):
        if step.version in applied_versions:
            latest_version = step.version
            break
    if latest_version is None and applied_versions:
        latest_version = max(applied_versions)

    dated_rows = [r for r in rows if isinstance(r.get("applied_at"), datetime)]
    last_applied_at: str | None = None
    executed_by_role = "msb_admin" if target_schema == "public" else DB_OWNER_ROLE
    if dated_rows:
        latest_row = max(dated_rows, key=lambda r: (r["applied_at"], str(r["version"])))
        last_applied_at = latest_row["applied_at"].isoformat()
        if latest_row.get("executed_by_role"):
            executed_by_role = str(latest_row["executed_by_role"])

    return {
        "target_schema": target_schema,
        "company_slug": company_slug,
        "status": status,
        "applied_count": len(matched_applied),
        "expected_count": len(expected_steps),
        "latest_version": latest_version,
        "up_to_date": expected_versions.issubset(applied_versions),
        "last_applied_at": last_applied_at,
        "executed_by_role": executed_by_role,
        "alembic_revisions": alembic_revisions,
    }


def get_migration_status() -> dict[str, Any]:
    """Read migration status for public and every company schema, enriched with Alembic heads."""
    with control_session() as conn:
        history_rows = (
            conn.execute(
                select(
                    SchemaMigrationHistoryModel.target_schema,
                    SchemaMigrationHistoryModel.version,
                    SchemaMigrationHistoryModel.applied_at,
                    SchemaMigrationHistoryModel.executed_by_role,
                ).order_by(
                    SchemaMigrationHistoryModel.target_schema.asc(),
                    SchemaMigrationHistoryModel.version.asc(),
                )
            )
            .mappings()
            .all()
        )
        companies = (
            conn.execute(
                text(
                    "SELECT slug, schema_name, status FROM public.companies "
                    "WHERE status <> 'purged' ORDER BY created_at ASC"
                )
            )
            .mappings()
            .all()
        )

    history_by_schema: dict[str, list[dict[str, Any]]] = {}
    for row in history_rows:
        schema_key = str(row["target_schema"])
        history_by_schema.setdefault(schema_key, []).append(dict(row))

    alembic_by_schema: dict[str, list[str]] = {}
    with owner_transaction() as owner_conn:
        alembic_by_schema["public"] = get_alembic_revisions(owner_conn, "public")
        for company in companies:
            schema_name = str(company["schema_name"])
            alembic_by_schema[schema_name] = get_alembic_revisions(owner_conn, schema_name)

    schemas: list[dict[str, Any]] = [
        _summarize_schema_status(
            target_schema="public",
            company_slug=None,
            status="active",
            expected_steps=CONTROL_MIGRATIONS,
            rows=history_by_schema.get("public", []),
            alembic_revisions=alembic_by_schema.get("public", []),
        )
    ]
    for company in companies:
        schema_name = str(company["schema_name"])
        schemas.append(
            _summarize_schema_status(
                target_schema=schema_name,
                company_slug=str(company["slug"]),
                status=str(company["status"]),
                expected_steps=COMPANY_MIGRATIONS,
                rows=history_by_schema.get(schema_name, []),
                alembic_revisions=alembic_by_schema.get(schema_name, []),
            )
        )

    return {
        "migration_engine": "alembic",
        "alembic_heads": list_alembic_heads(),
        "latest_control_version": CONTROL_MIGRATIONS[-1].version,
        "latest_company_version": COMPANY_MIGRATIONS[-1].version,
        "total_control_migrations": len(CONTROL_MIGRATIONS),
        "total_company_migrations": len(COMPANY_MIGRATIONS),
        "tenant_migrations_managed_by": DB_OWNER_ROLE,
        "schemas": schemas,
    }
