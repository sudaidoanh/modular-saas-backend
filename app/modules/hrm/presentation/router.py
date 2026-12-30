from __future__ import annotations

import re
from datetime import date
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from app.modules.accounting.infrastructure.repository import SqlAlchemyAccountingRepository
from app.organization.audit.infrastructure.repository import SqlAlchemyAuditRepository
from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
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

PAY_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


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


class PayrollRunRequest(BaseModel):
    pay_month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    branch_id: str | None = None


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

    def list_employees_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        from_clause = "FROM employees e JOIN branches b ON b.id = e.branch_id "
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if branch_id:
            where_clauses.append("e.branch_id = :bid")
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(e.full_name ILIKE :q_name OR e.email ILIKE :q_email "
                "OR e.employee_code ILIKE :q_code OR e.department ILIKE :q_dept)"
            )
            params["q_name"] = pattern
            params["q_email"] = pattern
            params["q_code"] = pattern
            params["q_dept"] = pattern

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(text(f"SELECT COUNT(*) {from_clause}{where_sql}"), params).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT e.id, e.branch_id, b.name AS branch_name, e.employee_code, "
                        "e.full_name, e.email, e.department, e.job_title, "
                        f"e.monthly_salary_cents, e.status, e.hired_at {from_clause}{where_sql} "
                        "ORDER BY e.hired_at DESC, e.employee_code ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            items = [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]),
                    "hired_at": r["hired_at"].isoformat(),
                }
                for r in rows
            ]
            return items, total_count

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

    def list_payroll_runs(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT pr.id, pr.branch_id, b.name AS branch_name, pr.pay_month, "
            "pr.employee_count, pr.total_salary_cents, pr.journal_entry_id, "
            "je.entry_number, pr.status, pr.run_by_email, pr.created_at "
            "FROM payroll_runs pr "
            "JOIN branches b ON b.id = pr.branch_id "
            "JOIN journal_entries je ON je.id = pr.journal_entry_id "
        )
        params: dict[str, Any] = {}
        if branch_id:
            query += "WHERE pr.branch_id = :bid "
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        query += "ORDER BY pr.pay_month DESC, pr.created_at DESC"
        with company_session(ctx) as conn:
            rows = conn.execute(text(query), params).mappings().all()
            return [
                {
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]),
                    "branch_name": str(r["branch_name"]),
                    "pay_month": str(r["pay_month"]),
                    "employee_count": int(r["employee_count"]),
                    "total_salary_cents": int(r["total_salary_cents"]),
                    "journal_entry_id": str(r["journal_entry_id"]),
                    "entry_number": str(r["entry_number"]),
                    "status": str(r["status"]),
                    "run_by_email": str(r["run_by_email"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]

    def run_monthly_payroll(
        self,
        ctx: CompanyContext,
        pay_month: str,
        branch_id: str | None,
        run_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]:
        if not PAY_MONTH_RE.match(pay_month):
            raise ValidationError(f"Invalid pay_month '{pay_month}': expected YYYY-MM")

        bid = (
            _parse_uuid(branch_id, "branch_id")
            if branch_id
            else SqlAlchemyBranchRepository().get_default_branch_id(ctx)
        )
        entry_date = date(int(pay_month[:4]), int(pay_month[5:7]), 28)
        run_id = uuid4()
        branch_name = ""

        try:
            with company_session(ctx) as conn:
                branch_row = (
                    conn.execute(
                        text("SELECT id, name FROM branches WHERE id = :bid"),
                        {"bid": bid},
                    )
                    .mappings()
                    .first()
                )
                if not branch_row:
                    raise NotFoundError(f"Branch '{bid}' not found")
                branch_name = str(branch_row["name"])

                dup = conn.execute(
                    text("SELECT 1 FROM payroll_runs WHERE pay_month = :pm AND branch_id = :bid"),
                    {"pm": pay_month, "bid": bid},
                ).first()
                if dup:
                    raise ConflictError(
                        f"Payroll for {pay_month} on branch '{branch_name}' has already been posted"
                    )

                agg = (
                    conn.execute(
                        text(
                            "SELECT COUNT(*) AS cnt, "
                            "COALESCE(SUM(monthly_salary_cents), 0) AS total "
                            "FROM employees WHERE branch_id = :bid AND status = 'active'"
                        ),
                        {"bid": bid},
                    )
                    .mappings()
                    .one()
                )
                cnt = int(agg["cnt"])
                total = int(agg["total"])
                if cnt == 0 or total <= 0:
                    raise ValidationError("No active salaried employees found in target branch")

                journal = SqlAlchemyAccountingRepository().post_balanced_journal(
                    ctx=ctx,
                    branch_id=bid,
                    reference_type="hrm_payroll_run",
                    reference_id=run_id,
                    description=f"Monthly Payroll {pay_month} — {branch_name} ({cnt} staff)",
                    lines=[
                        ("5300", total, 0, f"Payroll expense {pay_month}"),
                        ("1120", 0, total, f"Payroll bank disbursement {pay_month}"),
                    ],
                    entry_date=entry_date,
                    conn=conn,
                )
                journal_entry_id = UUID(str(journal["id"]))
                entry_number = str(journal["entry_number"])

                inserted = (
                    conn.execute(
                        text(
                            "INSERT INTO payroll_runs "
                            "(id, company_id, branch_id, pay_month, employee_count, "
                            "total_salary_cents, journal_entry_id, status, run_by_email) "
                            "VALUES (:id, :cid, :bid, :pm, :cnt, :total, :jeid, 'posted', :email) "
                            "RETURNING id, branch_id, pay_month, employee_count, "
                            "total_salary_cents, journal_entry_id, status, run_by_email, created_at"
                        ),
                        {
                            "id": run_id,
                            "cid": ctx.company_id,
                            "bid": bid,
                            "pm": pay_month,
                            "cnt": cnt,
                            "total": total,
                            "jeid": journal_entry_id,
                            "email": run_by_email,
                        },
                    )
                    .mappings()
                    .one()
                )
                SqlAlchemyAuditRepository().record_event(
                    ctx=ctx,
                    actor_email=run_by_email,
                    actor_role=actor_role,
                    action="hrm.payroll_run",
                    resource_type="payroll_run",
                    resource_id=str(run_id),
                    metadata={
                        "pay_month": pay_month,
                        "branch_name": branch_name,
                        "employee_count": cnt,
                        "total_salary_cents": total,
                        "journal_entry_id": str(journal_entry_id),
                        "entry_number": entry_number,
                    },
                    branch_id=bid,
                    conn=conn,
                )
        except IntegrityError as exc:
            raise ConflictError(
                f"Payroll for {pay_month} on branch '{branch_name}' has already been posted"
            ) from exc

        return {
            "id": str(inserted["id"]),
            "branch_id": str(inserted["branch_id"]),
            "branch_name": branch_name,
            "pay_month": str(inserted["pay_month"]),
            "employee_count": int(inserted["employee_count"]),
            "total_salary_cents": int(inserted["total_salary_cents"]),
            "journal_entry_id": str(inserted["journal_entry_id"]),
            "entry_number": entry_number,
            "status": str(inserted["status"]),
            "run_by_email": str(inserted["run_by_email"]),
            "created_at": inserted["created_at"].isoformat(),
        }


@router.get("/employees")
def list_employees(
    response: Response,
    branch_id: str | None = None,
    q: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total_count = SqlAlchemyHrmRepository().list_employees_paginated(
            ctx,
            branch_id=effective_branch,
            q=q,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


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


@router.get("/payroll")
def list_payroll_runs(
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        return SqlAlchemyHrmRepository().list_payroll_runs(ctx, branch_id=effective_branch)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/payroll/run", status_code=201)
def run_monthly_payroll(
    body: PayrollRunRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
) -> dict[str, Any]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, body.branch_id)
    role = principal.role_for_company(ctx.slug)
    try:
        return SqlAlchemyHrmRepository().run_monthly_payroll(
            ctx,
            pay_month=body.pay_month,
            branch_id=effective_branch,
            run_by_email=principal.email,
            actor_role=role.value if role else "",
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
