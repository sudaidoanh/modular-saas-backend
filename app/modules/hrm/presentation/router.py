from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.organization.branches.presentation.router import SqlAlchemyBranchRepository
from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import ConflictError, DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/hrm", tags=["hrm"])


class EmployeeCreateRequest(BaseModel):
    branch_id: str | None = None
    employee_code: str = Field(..., min_length=2, max_length=32)
    full_name: str = Field(..., min_length=2, max_length=120)
    email: str = Field(..., min_length=4, max_length=160)
    department: str = Field(..., min_length=2, max_length=64)
    job_title: str = Field(..., min_length=2, max_length=80)
    monthly_salary_cents: int = Field(..., ge=0)


class SqlAlchemyHrmRepository:
    def list_employees(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT e.id, e.branch_id, b.name AS branch_name, e.employee_code, e.full_name, "
            "e.email, e.department, e.job_title, e.monthly_salary_cents, e.status, e.hired_at "
            "FROM employees e JOIN branches b ON b.id = e.branch_id "
        )
        params: dict[str, Any] = {}
        if branch_id:
            query += "WHERE e.branch_id = :bid "
            params["bid"] = UUID(branch_id)
        query += "ORDER BY e.hired_at DESC, e.employee_code ASC"
        with company_session(ctx) as conn:
            rows = conn.execute(text(query), params).mappings().all()
            return [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]),
                    "hired_at": r["hired_at"].isoformat(),
                }
                for r in rows
            ]

    def create_employee(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        eid = uuid4()
        bid = (
            UUID(str(data["branch_id"]))
            if data.get("branch_id")
            else SqlAlchemyBranchRepository().get_default_branch_id(ctx)
        )
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO employees (id, company_id, branch_id, employee_code, "
                        "full_name, email, department, job_title, monthly_salary_cents) "
                        "VALUES (:id, :cid, :bid, :code, :fname, :email, :dept, :title, :sal)"
                    ),
                    {
                        "id": eid,
                        "cid": ctx.company_id,
                        "bid": bid,
                        "code": str(data["employee_code"]).strip().upper(),
                        "fname": str(data["full_name"]).strip(),
                        "email": str(data["email"]).strip().lower(),
                        "dept": str(data["department"]).strip(),
                        "title": str(data["job_title"]).strip(),
                        "sal": int(data["monthly_salary_cents"]),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Employee code '{data['employee_code']}' already exists") from exc
        return {**data, "id": str(eid), "branch_id": str(bid)}


@router.get("/employees")
def list_employees(
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_READ)),
) -> list[dict[str, Any]]:
    effective_branch = principal.branch_scope_for(ctx.slug) or branch_id
    return SqlAlchemyHrmRepository().list_employees(ctx, branch_id=effective_branch)


@router.post("/employees", status_code=201)
def create_employee(
    body: EmployeeCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyHrmRepository().create_employee(ctx, body.model_dump())
    except DomainError as exc:
        raise_http_from_domain(exc)
