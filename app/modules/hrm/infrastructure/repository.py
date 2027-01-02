from __future__ import annotations

import re
from contextlib import nullcontext
from datetime import date
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import ColumnElement

from app.modules.accounting.public import (
    get_journal_entry_numbers_by_ids,
    post_payroll_journal,
)
from app.modules.hrm.infrastructure.models import EmployeeModel, PayrollRunModel
from app.organization.audit import public as audit_public
from app.organization.branches.public import (
    get_branch_by_id,
    get_branches_by_ids,
    get_default_branch,
)
from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)

PAY_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def _resolve_default_branch_id(ctx: CompanyContext, conn: Connection) -> UUID:
    default_branch = get_default_branch(ctx, conn=conn)
    if default_branch is None:
        raise ValidationError("Company has no active branches configured")
    return UUID(str(default_branch["id"]))


class SqlAlchemyHrmRepository:
    @staticmethod
    def _serialize_employee(model: EmployeeModel, branch_name: str) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "branch_id": str(model.branch_id),
            "branch_name": branch_name,
            "employee_code": str(model.employee_code),
            "full_name": str(model.full_name),
            "email": str(model.email),
            "department": str(model.department),
            "job_title": str(model.job_title),
            "monthly_salary_cents": int(model.monthly_salary_cents),
            "status": str(model.status),
            "version_lock": int(model.version_lock),
            "hired_at": model.hired_at.isoformat(),
        }

    @staticmethod
    def _serialize_payroll_run(
        model: PayrollRunModel,
        branch_name: str,
        entry_number: str | None,
    ) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "branch_id": str(model.branch_id),
            "branch_name": branch_name,
            "pay_month": str(model.pay_month),
            "employee_count": int(model.employee_count),
            "total_salary_cents": int(model.total_salary_cents),
            "journal_entry_id": str(model.journal_entry_id) if model.journal_entry_id else None,
            "entry_number": entry_number,
            "status": str(model.status),
            "run_by_email": str(model.run_by_email),
            "created_at": model.created_at.isoformat(),
        }

    def _fetch_employee_by_id(
        self, ctx: CompanyContext, conn: Connection, employee_id: UUID
    ) -> dict[str, Any]:
        model = orm_session(conn).scalar(
            select(EmployeeModel).where(EmployeeModel.id == employee_id)
        )
        if model is None:
            raise NotFoundError("Employee not found")
        branch = get_branch_by_id(ctx, model.branch_id, conn=conn)
        branch_name = str(branch["name"]) if branch else ""
        return self._serialize_employee(model, branch_name)

    def get_employee(self, ctx: CompanyContext, employee_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            return self._fetch_employee_by_id(ctx, conn, employee_id)

    def list_employees(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        stmt = select(EmployeeModel)
        if branch_id:
            stmt = stmt.where(EmployeeModel.branch_id == _parse_uuid(branch_id, "branch_id"))
        stmt = stmt.order_by(EmployeeModel.hired_at.desc(), EmployeeModel.employee_code.asc())
        with company_read_only_session(ctx) as conn:
            models = orm_session(conn).scalars(stmt).all()
            branch_ids = [m.branch_id for m in models]
            branches_by_id = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}
            return [
                self._serialize_employee(
                    m,
                    str(branches_by_id[m.branch_id]["name"])
                    if m.branch_id in branches_by_id
                    else "",
                )
                for m in models
            ]

    def list_employees_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[ColumnElement[bool]] = []
        if branch_id:
            conditions.append(EmployeeModel.branch_id == _parse_uuid(branch_id, "branch_id"))
        clean_status = status.strip().lower() if status else ""
        if clean_status:
            conditions.append(EmployeeModel.status == clean_status)
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            conditions.append(
                or_(
                    EmployeeModel.full_name.ilike(pattern),
                    EmployeeModel.email.ilike(pattern),
                    EmployeeModel.employee_code.ilike(pattern),
                    EmployeeModel.department.ilike(pattern),
                )
            )

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(EmployeeModel).where(*conditions)) or 0
            )
            models = db.scalars(
                select(EmployeeModel)
                .where(*conditions)
                .order_by(EmployeeModel.hired_at.desc(), EmployeeModel.employee_code.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            branch_ids = [m.branch_id for m in models]
            branches_by_id = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}
            items = [
                self._serialize_employee(
                    m,
                    str(branches_by_id[m.branch_id]["name"])
                    if m.branch_id in branches_by_id
                    else "",
                )
                for m in models
            ]
            return items, total_count

    def get_employee_branch_id(self, ctx: CompanyContext, employee_id: UUID) -> str:
        with company_read_only_session(ctx) as conn:
            bid = orm_session(conn).scalar(
                select(EmployeeModel.branch_id).where(EmployeeModel.id == employee_id)
            )
            if bid is None:
                raise NotFoundError("Employee not found")
            return str(bid)

    def create_employee(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        eid = uuid4()
        explicit_bid = (
            _parse_uuid(str(data["branch_id"]), "branch_id") if data.get("branch_id") else None
        )
        try:
            with company_session(ctx) as conn:
                bid = explicit_bid or _resolve_default_branch_id(ctx, conn)
                db = orm_session(conn)
                db.add(
                    EmployeeModel(
                        id=eid,
                        company_id=ctx.company_id,
                        branch_id=bid,
                        employee_code=str(data["employee_code"]).strip().upper(),
                        full_name=str(data["full_name"]).strip(),
                        email=str(data["email"]).strip().lower(),
                        department=str(data["department"]).strip(),
                        job_title=str(data["job_title"]).strip(),
                        monthly_salary_cents=int(data["monthly_salary_cents"]),
                    )
                )
                db.flush()
        except IntegrityError as exc:
            raise ConflictError(f"Employee code '{data['employee_code']}' already exists") from exc
        return {**data, "id": str(eid), "branch_id": str(bid), "version_lock": 1}

    def update_employee(
        self, ctx: CompanyContext, employee_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            with company_session(ctx) as conn:
                db = orm_session(conn)
                existing = db.scalar(
                    select(EmployeeModel).where(EmployeeModel.id == employee_id).with_for_update()
                )
                if existing is None:
                    raise NotFoundError("Employee not found")

                values: dict[str, Any] = {}

                if data.get("branch_id") is not None:
                    values["branch_id"] = _parse_uuid(str(data["branch_id"]), "branch_id")

                if data.get("full_name") is not None:
                    clean_name = str(data["full_name"]).strip()
                    if len(clean_name) < 2:
                        raise ValidationError("Employee full_name must be at least 2 characters")
                    values["full_name"] = clean_name

                if data.get("email") is not None:
                    clean_email = str(data["email"]).strip().lower()
                    if len(clean_email) < 4 or len(clean_email) > 160:
                        raise ValidationError("Employee email must be between 4 and 160 characters")
                    values["email"] = clean_email

                if data.get("department") is not None:
                    clean_dept = str(data["department"]).strip()
                    if len(clean_dept) < 2 or len(clean_dept) > 64:
                        raise ValidationError(
                            "Employee department must be between 2 and 64 characters"
                        )
                    values["department"] = clean_dept

                if data.get("job_title") is not None:
                    clean_title = str(data["job_title"]).strip()
                    if len(clean_title) < 2 or len(clean_title) > 80:
                        raise ValidationError(
                            "Employee job_title must be between 2 and 80 characters"
                        )
                    values["job_title"] = clean_title

                if data.get("monthly_salary_cents") is not None:
                    salary = int(data["monthly_salary_cents"])
                    if salary < 0:
                        raise ValidationError("monthly_salary_cents must be >= 0")
                    values["monthly_salary_cents"] = salary

                if data.get("status") is not None:
                    clean_status = str(data["status"]).strip().lower()
                    if not clean_status or len(clean_status) > 24:
                        raise ValidationError("Employee status must be between 1 and 24 characters")
                    values["status"] = clean_status

                expected_version = data.get("version_lock")
                if values:
                    values["version_lock"] = EmployeeModel.version_lock + 1
                    upd_stmt = update(EmployeeModel).where(EmployeeModel.id == employee_id)
                    if expected_version is not None:
                        upd_stmt = upd_stmt.where(
                            EmployeeModel.version_lock == int(expected_version)
                        )
                    updated_id = db.scalar(upd_stmt.values(**values).returning(EmployeeModel.id))
                    if updated_id is None:
                        raise ConflictError(
                            f"Stale record version: expected v{expected_version}, "
                            f"current v{int(existing.version_lock)} — reload and retry"
                        )
                elif expected_version is not None and int(existing.version_lock) != int(
                    expected_version
                ):
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(existing.version_lock)} — reload and retry"
                    )
                return self._fetch_employee_by_id(ctx, conn, employee_id)
        except IntegrityError as exc:
            raise ValidationError("Invalid branch_id reference") from exc

    def delete_employee(self, ctx: CompanyContext, employee_id: UUID) -> None:
        with company_session(ctx) as conn:
            deleted = orm_session(conn).scalar(
                delete(EmployeeModel)
                .where(EmployeeModel.id == employee_id)
                .returning(EmployeeModel.id)
            )
            if deleted is None:
                raise NotFoundError("Employee not found")

    def list_payroll_runs(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        stmt = select(PayrollRunModel)
        if branch_id:
            stmt = stmt.where(PayrollRunModel.branch_id == _parse_uuid(branch_id, "branch_id"))
        stmt = stmt.order_by(PayrollRunModel.pay_month.desc(), PayrollRunModel.created_at.desc())
        with company_read_only_session(ctx) as conn:
            models = orm_session(conn).scalars(stmt).all()
            branch_ids = [m.branch_id for m in models]
            branches_by_id = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}
            entry_numbers: dict[UUID, str] = {}
            if ctx.has_module(ModuleKey.ACCOUNTING):
                je_ids = [m.journal_entry_id for m in models if m.journal_entry_id is not None]
                if je_ids:
                    entry_numbers = get_journal_entry_numbers_by_ids(ctx, je_ids, conn=conn)
            return [
                self._serialize_payroll_run(
                    m,
                    str(branches_by_id[m.branch_id]["name"])
                    if m.branch_id in branches_by_id
                    else "",
                    entry_numbers.get(m.journal_entry_id) if m.journal_entry_id else None,
                )
                for m in models
            ]

    def list_payroll_runs_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        pay_month: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[ColumnElement[bool]] = []
        if branch_id:
            conditions.append(PayrollRunModel.branch_id == _parse_uuid(branch_id, "branch_id"))
        clean_month = pay_month.strip() if pay_month else ""
        if clean_month:
            conditions.append(PayrollRunModel.pay_month == clean_month)

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(PayrollRunModel).where(*conditions)) or 0
            )
            models = db.scalars(
                select(PayrollRunModel)
                .where(*conditions)
                .order_by(
                    PayrollRunModel.pay_month.desc(),
                    PayrollRunModel.created_at.desc(),
                    PayrollRunModel.id.asc(),
                )
                .limit(page_size)
                .offset(offset)
            ).all()
            branch_ids = [m.branch_id for m in models]
            branches_by_id = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}
            entry_numbers: dict[UUID, str] = {}
            if ctx.has_module(ModuleKey.ACCOUNTING):
                je_ids = [m.journal_entry_id for m in models if m.journal_entry_id is not None]
                if je_ids:
                    entry_numbers = get_journal_entry_numbers_by_ids(ctx, je_ids, conn=conn)
            items = [
                self._serialize_payroll_run(
                    m,
                    str(branches_by_id[m.branch_id]["name"])
                    if m.branch_id in branches_by_id
                    else "",
                    entry_numbers.get(m.journal_entry_id) if m.journal_entry_id else None,
                )
                for m in models
            ]
            return items, total_count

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

        explicit_bid = _parse_uuid(branch_id, "branch_id") if branch_id else None
        entry_date = date(int(pay_month[:4]), int(pay_month[5:7]), 28)
        run_id = uuid4()
        branch_name = ""

        try:
            with company_session(ctx) as conn:
                bid = explicit_bid or _resolve_default_branch_id(ctx, conn)
                branch_row = get_branch_by_id(ctx, bid, conn=conn)
                if not branch_row:
                    raise NotFoundError(f"Branch '{bid}' not found")
                branch_name = str(branch_row["name"])

                db = orm_session(conn)
                dup = db.scalar(
                    select(PayrollRunModel.id).where(
                        PayrollRunModel.pay_month == pay_month,
                        PayrollRunModel.branch_id == bid,
                    )
                )
                if dup is not None:
                    raise ConflictError(
                        f"Payroll for {pay_month} on branch '{branch_name}' has already been posted"
                    )

                agg = (
                    db.execute(
                        select(
                            func.count().label("cnt"),
                            func.coalesce(func.sum(EmployeeModel.monthly_salary_cents), 0).label(
                                "total"
                            ),
                        ).where(
                            EmployeeModel.branch_id == bid,
                            EmployeeModel.status == "active",
                        )
                    )
                    .mappings()
                    .one()
                )
                cnt = int(agg["cnt"])
                total = int(agg["total"])
                if cnt == 0 or total <= 0:
                    raise ValidationError("No active salaried employees found in target branch")

                journal_entry_id: UUID | None = None
                entry_number: str | None = None
                if ctx.has_module(ModuleKey.ACCOUNTING):
                    journal = post_payroll_journal(
                        ctx=ctx,
                        branch_id=bid,
                        payroll_run_id=run_id,
                        pay_month=pay_month,
                        branch_name=branch_name,
                        employee_count=cnt,
                        total_salary_cents=total,
                        entry_date=entry_date,
                        conn=conn,
                    )
                    journal_entry_id = UUID(str(journal["id"]))
                    entry_number = str(journal["entry_number"])

                inserted = PayrollRunModel(
                    id=run_id,
                    company_id=ctx.company_id,
                    branch_id=bid,
                    pay_month=pay_month,
                    employee_count=cnt,
                    total_salary_cents=total,
                    journal_entry_id=journal_entry_id,
                    status="posted",
                    run_by_email=run_by_email,
                )
                db.add(inserted)
                db.flush()
                db.refresh(inserted)

                audit_public.record_audit_event(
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
                        "journal_entry_id": str(journal_entry_id) if journal_entry_id else None,
                        "entry_number": entry_number,
                    },
                    branch_id=bid,
                    conn=conn,
                )
                return self._serialize_payroll_run(inserted, branch_name, entry_number)
        except IntegrityError as exc:
            raise ConflictError(
                f"Payroll for {pay_month} on branch '{branch_name}' has already been posted"
            ) from exc

    def count_employees(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "employees"):
                return 0
            return int(
                orm_session(active_conn).scalar(select(func.count()).select_from(EmployeeModel))
                or 0
            )
