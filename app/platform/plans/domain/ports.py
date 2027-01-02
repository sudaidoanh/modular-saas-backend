from __future__ import annotations

from typing import Any, Protocol

from app.shared_kernel.domain.ports import TransactionHandle


class PlanRepositoryPort(Protocol):
    def seed_default_plans(self, *, conn: TransactionHandle | None = None) -> None: ...

    def seed_default_modules(self, *, conn: TransactionHandle | None = None) -> None: ...

    def list_plans(self, *, conn: TransactionHandle | None = None) -> list[dict[str, Any]]: ...

    def get_plan(
        self, code: str, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None: ...

    def get_plans_map(
        self, *, conn: TransactionHandle | None = None
    ) -> dict[str, dict[str, Any]]: ...

    def list_module_catalog(
        self, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]: ...

    def get_module_catalog_item(
        self, code: str, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None: ...

    def get_module_catalog_map(
        self, *, conn: TransactionHandle | None = None
    ) -> dict[str, dict[str, Any]]: ...

    def update_plan(self, plan_code: str, data: dict[str, Any]) -> dict[str, Any]: ...
