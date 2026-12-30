from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import Connection, text

from app.shared_kernel.infrastructure.db.company_ddl import provision_company_schema
from app.shared_kernel.infrastructure.db.control_ddl import ensure_control_plane_tables
from app.shared_kernel.infrastructure.db.session import admin_transaction, control_session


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
)


def _record_migrations(
    conn: Connection,
    target_schema: str,
    steps: tuple[MigrationStep, ...],
) -> tuple[int, int]:
    applied = 0
    skipped = 0
    existing_rows = (
        conn.execute(
            text(
                "SELECT version, checksum FROM public.schema_migration_history "
                "WHERE target_schema = :target_schema"
            ),
            {"target_schema": target_schema},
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
            text(
                "INSERT INTO public.schema_migration_history "
                "(id, target_schema, version, description, checksum) "
                "VALUES (:id, :target_schema, :version, :description, :checksum) "
                "ON CONFLICT (target_schema, version) DO NOTHING "
                "RETURNING version"
            ),
            {
                "id": uuid4(),
                "target_schema": target_schema,
                "version": step.version,
                "description": step.description,
                "checksum": expected_checksum,
            },
        ).first()
        if inserted is not None:
            applied += 1
        else:
            stored_row = (
                conn.execute(
                    text(
                        "SELECT checksum FROM public.schema_migration_history "
                        "WHERE target_schema = :target_schema AND version = :version"
                    ),
                    {"target_schema": target_schema, "version": step.version},
                )
                .mappings()
                .first()
            )
            if stored_row and str(stored_row["checksum"]) != expected_checksum:
                raise RuntimeError(
                    f"Migration checksum drift detected for {target_schema}.{step.version}"
                )
            skipped += 1
    return applied, skipped


def record_company_migrations(conn: Connection, schema_name: str) -> tuple[int, int]:
    """Idempotently record all company schema migration versions for a provisioned company."""
    return _record_migrations(conn, schema_name, COMPANY_MIGRATIONS)


def run_all_migrations() -> dict[str, Any]:
    """Idempotently apply control-plane and every company schema migration (active & suspended)."""
    total_applied = 0
    total_skipped = 0
    schema_results: list[dict[str, Any]] = []

    with admin_transaction() as conn:
        ensure_control_plane_tables(conn)
        ctrl_applied, ctrl_skipped = _record_migrations(conn, "public", CONTROL_MIGRATIONS)
        total_applied += ctrl_applied
        total_skipped += ctrl_skipped
        schema_results.append(
            {
                "target_schema": "public",
                "company_slug": None,
                "status": "active",
                "applied_count": ctrl_applied,
                "skipped_count": ctrl_skipped,
                "latest_version": CONTROL_MIGRATIONS[-1].version,
            }
        )

        companies = (
            conn.execute(
                text(
                    "SELECT slug, schema_name, status FROM public.companies ORDER BY created_at ASC"
                )
            )
            .mappings()
            .all()
        )
        for company in companies:
            schema_name = str(company["schema_name"])
            provision_company_schema(conn, schema_name)
            comp_applied, comp_skipped = record_company_migrations(conn, schema_name)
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
                }
            )

    return {
        "applied_count": total_applied,
        "skipped_count": total_skipped,
        "latest_control_version": CONTROL_MIGRATIONS[-1].version,
        "latest_company_version": COMPANY_MIGRATIONS[-1].version,
        "schemas": schema_results,
    }


def _summarize_schema_status(
    target_schema: str,
    company_slug: str | None,
    status: str,
    expected_steps: tuple[MigrationStep, ...],
    rows: list[dict[str, Any]],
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

    timestamps = [r["applied_at"] for r in rows if isinstance(r["applied_at"], datetime)]
    last_applied_at = max(timestamps).isoformat() if timestamps else None

    return {
        "target_schema": target_schema,
        "company_slug": company_slug,
        "status": status,
        "applied_count": len(matched_applied),
        "expected_count": len(expected_steps),
        "latest_version": latest_version,
        "up_to_date": expected_versions.issubset(applied_versions),
        "last_applied_at": last_applied_at,
    }


def get_migration_status() -> dict[str, Any]:
    """Read migration status for public and every company schema via app_runtime control_session."""
    with control_session() as conn:
        history_rows = (
            conn.execute(
                text(
                    "SELECT target_schema, version, applied_at "
                    "FROM public.schema_migration_history "
                    "ORDER BY target_schema ASC, version ASC"
                )
            )
            .mappings()
            .all()
        )
        companies = (
            conn.execute(
                text(
                    "SELECT slug, schema_name, status FROM public.companies ORDER BY created_at ASC"
                )
            )
            .mappings()
            .all()
        )

    history_by_schema: dict[str, list[dict[str, Any]]] = {}
    for row in history_rows:
        schema_key = str(row["target_schema"])
        history_by_schema.setdefault(schema_key, []).append(dict(row))

    schemas: list[dict[str, Any]] = [
        _summarize_schema_status(
            target_schema="public",
            company_slug=None,
            status="active",
            expected_steps=CONTROL_MIGRATIONS,
            rows=history_by_schema.get("public", []),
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
            )
        )

    return {
        "latest_control_version": CONTROL_MIGRATIONS[-1].version,
        "latest_company_version": COMPANY_MIGRATIONS[-1].version,
        "total_control_migrations": len(CONTROL_MIGRATIONS),
        "total_company_migrations": len(COMPANY_MIGRATIONS),
        "schemas": schemas,
    }
