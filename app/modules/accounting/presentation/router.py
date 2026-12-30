from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Response

from app.modules.accounting.application.service import AccountingApplicationService
from app.modules.accounting.presentation.schemas import (
    ManualJournalRequest,
    PeriodLockCreateRequest,
)
from app.modules.accounting.presentation.validators import (
    parse_uuid,
    validate_date_range,
    validate_journal_lines_balanced,
    validate_period_month,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, ModuleKey, Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter(prefix="/api/admin/accounting", tags=["accounting"])


@router.get("/trial-balance")
def trial_balance(
    branch_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> dict[str, Any]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        validate_date_range(date_from, date_to)
        return AccountingApplicationService().get_trial_balance(
            ctx,
            branch_id=effective_branch,
            date_from=date_from,
            date_to=date_to,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/statements")
def financial_statements(
    branch_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> dict[str, Any]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        validate_date_range(date_from, date_to)
        return AccountingApplicationService().get_financial_statements(
            ctx,
            branch_id=effective_branch,
            date_from=date_from,
            date_to=date_to,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/journals")
def list_journals(
    response: Response,
    branch_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        validate_date_range(date_from, date_to)
        items, total_count = AccountingApplicationService().list_journals_paginated(
            ctx,
            branch_id=effective_branch,
            date_from=date_from,
            date_to=date_to,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.post("/journals", status_code=201)
def create_manual_journal(
    body: ManualJournalRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_WRITE)),
) -> dict[str, Any]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, body.branch_id)
    lines = [(ln.account_code, ln.debit_cents, ln.credit_cents, ln.memo) for ln in body.lines]
    payload = body.model_dump()
    payload["branch_id"] = effective_branch
    try:
        validate_journal_lines_balanced(lines)
        bid = parse_uuid(effective_branch, "branch_id") if effective_branch else None
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/accounting/journals",
            payload,
            response,
            lambda: AccountingApplicationService().create_manual_journal(
                ctx=ctx,
                branch_id=bid,
                description=body.description,
                lines=lines,
                entry_date=body.entry_date,
            ),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/period-locks")
def list_period_locks(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> list[dict[str, Any]]:
    try:
        return AccountingApplicationService().list_period_locks(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/period-locks", status_code=201)
def create_period_lock(
    body: PeriodLockCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_WRITE)),
) -> dict[str, Any]:
    try:
        validate_period_month(body.period_month)
        return AccountingApplicationService().create_period_lock(
            ctx,
            period_month=body.period_month,
            principal=principal,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/period-locks/{period_month}", status_code=204)
def delete_period_lock(
    period_month: str,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_WRITE)),
) -> None:
    try:
        validate_period_month(period_month)
        AccountingApplicationService().delete_period_lock(
            ctx,
            period_month=period_month,
            principal=principal,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
