from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey
from app.shared_kernel.infrastructure.db.alembic_runner import (
    get_alembic_revisions,
    list_alembic_heads,
)
from app.shared_kernel.infrastructure.db.company_ddl import assert_safe_schema_name
from app.shared_kernel.infrastructure.db.migrations import (
    get_migration_status,
    migrate_company_core_as_owner,
    migrate_company_module_as_owner,
    run_all_migrations,
    run_control_migrations,
)
from app.shared_kernel.infrastructure.db.session import owner_transaction


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Modular SaaS Backend multi-tenant Alembic migration CLI"
    )
    parser.add_argument(
        "--scope",
        choices=("all", "control", "company"),
        default="all",
        help="Target migration scope (default: all)",
    )
    parser.add_argument(
        "--schema",
        default=None,
        help="Target company schema (required when --scope company)",
    )
    parser.add_argument(
        "--module",
        default=None,
        choices=tuple(m.value for m in ModuleKey),
        help="Optional single module key when --scope company",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print current migration & Alembic revision status as JSON",
    )
    parser.add_argument(
        "--heads",
        action="store_true",
        help="Print Alembic branch heads as JSON",
    )
    return parser


def _execute_cli(args: argparse.Namespace) -> dict[str, Any]:
    if args.heads:
        return {
            "migration_engine": "alembic",
            "heads": list_alembic_heads(),
        }
    if args.status:
        return get_migration_status()
    if args.scope != "company":
        if args.schema:
            raise SystemExit(
                f"--schema is only valid with --scope company (got --scope {args.scope})"
            )
        if args.module:
            raise SystemExit(
                f"--module is only valid with --scope company (got --scope {args.scope})"
            )
    if args.scope == "control":
        return run_control_migrations()
    if args.scope == "company":
        raw_schema = str(args.schema or "").strip()
        if not raw_schema:
            raise SystemExit("--schema <company_schema> is required when --scope company")
        safe_schema = assert_safe_schema_name(raw_schema)
        if args.module:
            module_key = ModuleKey(args.module)
            applied_module = migrate_company_module_as_owner(safe_schema, module_key)
            with owner_transaction() as conn:
                revisions = get_alembic_revisions(conn, safe_schema)
            return {
                "migration_engine": "alembic",
                "scope": "company",
                "target_schema": safe_schema,
                "module": module_key.value,
                "applied": applied_module,
                "executed_by_role": DB_OWNER_ROLE,
                "alembic_revisions": revisions,
            }
        applied_count, skipped_count = migrate_company_core_as_owner(safe_schema)
        with owner_transaction() as conn:
            revisions = get_alembic_revisions(conn, safe_schema)
        return {
            "migration_engine": "alembic",
            "scope": "company",
            "target_schema": safe_schema,
            "applied_count": applied_count,
            "skipped_count": skipped_count,
            "executed_by_role": DB_OWNER_ROLE,
            "alembic_revisions": revisions,
        }
    return run_all_migrations()


def main(argv: Sequence[str] | None = None) -> None:
    """Kubernetes pre-deploy migration Job & operator CLI entrypoint."""
    if argv is None:
        result = run_all_migrations()
        print(json.dumps(result, indent=2), flush=True)
        return

    args = _build_parser().parse_args(list(argv))
    result = _execute_cli(args)
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
