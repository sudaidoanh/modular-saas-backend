from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class HrmRepositoryPort(Protocol):
    def get_employee(self, ctx: CompanyContext, employee_id: UUID) -> dict[str, Any]: ...

    def list_employees_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_employee_branch_id(self, ctx: CompanyContext, employee_id: UUID) -> str: ...

    def create_employee(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]: ...

    def update_employee(
        self, ctx: CompanyContext, employee_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]: ...

    def delete_employee(self, ctx: CompanyContext, employee_id: UUID) -> None: ...

    def list_payroll_runs(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]: ...

    def list_payroll_runs_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        pay_month: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def run_monthly_payroll(
        self,
        ctx: CompanyContext,
        pay_month: str,
        branch_id: str | None,
        run_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]: ...

    def count_employees(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...
