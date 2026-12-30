from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from app.organization.branches.presentation.router import SqlAlchemyBranchRepository
from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    DomainError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/hrm", tags=["hrm"])


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


class EmployeeCreateRequest(BaseModel):
    branch_id: str | None = None
    employee_code: str = Field(..., min_length=2, max_length=32)
    full_name: str = Field(..., min_length=2, max_length=120)
    email: str = Field(..., min_length=4, max_length=160)
    department: str = Field(..., min_length=2, max_length=64)
    job_title: str = Field(..., min_length=2, max_length=80)
    monthly_salary_cents: int = Field(..., ge=0)


class EmployeeUpdateRequest(BaseModel):
    branch_id: str | None = None
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    email: str | None = None
    department: str | None = None
    job_title: str | None = None
    monthly_salary_cents: int | None = Field(default=None, ge=0)
    status: str | None = None


class SqlAlchemyHrmRepository:
    @staticmethod
    def _fetch_employee_by_id(conn: Connection, employee_id: UUID) -> dict[str, Any]:
        row = (
            conn.execute(
                text(
                    "SELECT e.id, e.branch_id, b.name AS branch_name, e.employee_code, "
                    "e.full_name, e.email, e.department, e.job_title, e.monthly_salary_cents, "
                    "e.status, e.hired_at "
                    "FROM employees e JOIN branches b ON b.id = e.branch_id "
                    "WHERE e.id = :emp_id"
                ),
                {"emp_id": employee_id},
            )
            .mappings()
            .first()
        )
        if not row:
            raise NotFoundError("Employee not found")
        return {
            **dict(row),
            "id": str(row["id"]),
            "branch_id": str(row["branch_id"]),
            "hired_at": row["hired_at"].isoformat(),
        }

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
            params["bid"] = _parse_uuid(branch_id, "branch_id")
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

    def get_employee_branch_id(self, ctx: CompanyContext, employee_id: UUID) -> str:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text("SELECT branch_id FROM employees WHERE id = :emp_id"),
                    {"emp_id": employee_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Employee not found")
            return str(row["branch_id"])

    def create_employee(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        eid = uuid4()
        bid = (
            _parse_uuid(str(data["branch_id"]), "branch_id")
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

    def update_employee(
        self, ctx: CompanyContext, employee_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            with company_session(ctx) as conn:
                exists = conn.execute(
                    text("SELECT 1 FROM employees WHERE id = :emp_id"),
                    {"emp_id": employee_id},
                ).first()
                if not exists:
                    raise NotFoundError("Employee not found")

                set_clauses: list[str] = []
                params: dict[str, Any] = {"emp_id": employee_id}

                if data.get("branch_id") is not None:
                    set_clauses.append("branch_id = :bid_val")
                    params["bid_val"] = _parse_uuid(str(data["branch_id"]), "branch_id")

                if data.get("full_name") is not None:
                    clean_name = str(data["full_name"]).strip()
                    if len(clean_name) < 2:
                        raise ValidationError("Employee full_name must be at least 2 characters")
                    set_clauses.append("full_name = :fname_val")
                    params["fname_val"] = clean_name

                if data.get("email") is not None:
                    clean_email = str(data["email"]).strip().lower()
                    if len(clean_email) < 4 or len(clean_email) > 160:
                        raise ValidationError("Employee email must be between 4 and 160 characters")
                    set_clauses.append("email = :email_val")
                    params["email_val"] = clean_email

                if data.get("department") is not None:
                    clean_dept = str(data["department"]).strip()
                    if len(clean_dept) < 2 or len(clean_dept) > 64:
                        raise ValidationError(
                            "Employee department must be between 2 and 64 characters"
                        )
                    set_clauses.append("department = :dept_val")
                    params["dept_val"] = clean_dept

                if data.get("job_title") is not None:
                    clean_title = str(data["job_title"]).strip()
                    if len(clean_title) < 2 or len(clean_title) > 80:
                        raise ValidationError(
                            "Employee job_title must be between 2 and 80 characters"
                        )
                    set_clauses.append("job_title = :title_val")
                    params["title_val"] = clean_title

                if data.get("monthly_salary_cents") is not None:
                    salary = int(data["monthly_salary_cents"])
                    if salary < 0:
                        raise ValidationError("monthly_salary_cents must be >= 0")
                    set_clauses.append("monthly_salary_cents = :sal_val")
                    params["sal_val"] = salary

                if data.get("status") is not None:
                    clean_status = str(data["status"]).strip().lower()
                    if not clean_status or len(clean_status) > 24:
                        raise ValidationError("Employee status must be between 1 and 24 characters")
                    set_clauses.append("status = :status_val")
                    params["status_val"] = clean_status

                if set_clauses:
                    conn.execute(
                        text(f"UPDATE employees SET {', '.join(set_clauses)} WHERE id = :emp_id"),
                        params,
                    )
                return self._fetch_employee_by_id(conn, employee_id)
        except IntegrityError as exc:
            raise ValidationError("Invalid branch_id reference") from exc

    def delete_employee(self, ctx: CompanyContext, employee_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(
                text("DELETE FROM employees WHERE id = :emp_id"),
                {"emp_id": employee_id},
            )
            if res.rowcount == 0:
                raise NotFoundError("Employee not found")


@router.get("/employees")
def list_employees(
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        return SqlAlchemyHrmRepository().list_employees(ctx, branch_id=effective_branch)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/employees", status_code=201)
def create_employee(
    body: EmployeeCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
) -> dict[str, Any]:
    data = body.model_dump()
    data["branch_id"] = enforce_branch_scope(principal, ctx.slug, body.branch_id)
    try:
        return SqlAlchemyHrmRepository().create_employee(ctx, data)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/employees/{employee_id}")
def update_employee(
    employee_id: UUID,
    body: EmployeeUpdateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
) -> dict[str, Any]:
    repo = SqlAlchemyHrmRepository()
    try:
        existing_branch_id = repo.get_employee_branch_id(ctx, employee_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, existing_branch_id)
    data = body.model_dump(exclude_unset=True)
    if data.get("branch_id") is not None:
        enforce_branch_scope(principal, ctx.slug, data["branch_id"])
    try:
        return repo.update_employee(ctx, employee_id, data)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/employees/{employee_id}", status_code=204)
def delete_employee(
    employee_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
) -> Response:
    repo = SqlAlchemyHrmRepository()
    try:
        existing_branch_id = repo.get_employee_branch_id(ctx, employee_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, existing_branch_id)
    try:
        repo.delete_employee(ctx, employee_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)
