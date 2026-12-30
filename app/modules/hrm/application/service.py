from __future__ import annotations

from typing import Any
from uuid import UUID

from app.modules.hrm.infrastructure.repository import SqlAlchemyHrmRepository
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class HrmApplicationService:
    def __init__(self, hrm: SqlAlchemyHrmRepository | None = None) -> None:
        self._hrm = hrm or SqlAlchemyHrmRepository()

    def list_employees_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._hrm.list_employees_paginated(
            ctx,
            branch_id=branch_id,
            q=q,
            status=status,
            page=page,
            page_size=page_size,
        )

    def get_employee_branch_id(self, ctx: CompanyContext, employee_id: UUID) -> str:
        return self._hrm.get_employee_branch_id(ctx, employee_id)

    def get_employee(self, ctx: CompanyContext, employee_id: UUID) -> dict[str, Any]:
        return self._hrm.get_employee(ctx, employee_id)

    def create_employee(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        return self._hrm.create_employee(ctx, data)

    def update_employee(
        self, ctx: CompanyContext, employee_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        return self._hrm.update_employee(ctx, employee_id, data)

    def delete_employee(self, ctx: CompanyContext, employee_id: UUID) -> None:
        self._hrm.delete_employee(ctx, employee_id)

    def list_payroll_runs(
        self, ctx: CompanyContext, *, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        return self._hrm.list_payroll_runs(ctx, branch_id=branch_id)

    def list_payroll_runs_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        pay_month: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._hrm.list_payroll_runs_paginated(
            ctx,
            branch_id=branch_id,
            pay_month=pay_month,
            page=page,
            page_size=page_size,
        )

    def run_monthly_payroll(
        self,
        ctx: CompanyContext,
        *,
        pay_month: str,
        branch_id: str | None,
        principal: AuthPrincipal,
    ) -> dict[str, Any]:
        role = principal.role_for_company(ctx.slug)
        return self._hrm.run_monthly_payroll(
            ctx,
            pay_month=pay_month,
            branch_id=branch_id,
            run_by_email=principal.email,
            actor_role=role.value if role else "",
        )
