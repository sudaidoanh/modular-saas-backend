from __future__ import annotations

from typing import Any

from app.shared_kernel.infrastructure.db.migrations import (
    get_migration_status,
    run_all_migrations,
    run_control_migrations,
)


class MigrationRunnerAdapter:
    """Adapter exposing Alembic migration helpers as MigrationRunnerPort."""

    def get_migration_status(self) -> dict[str, Any]:
        return get_migration_status()

    def run_control_migrations(self) -> dict[str, Any]:
        return run_control_migrations()

    def run_all_migrations(self, *, acquire_lock: bool = True) -> dict[str, Any]:
        return run_all_migrations(acquire_lock=acquire_lock)
