from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from app.modules.hrm.application.service import HrmApplicationService
from app.modules.hrm.presentation.schemas import (
    EmployeeCreateRequest,
    EmployeeUpdateRequest,
    PayrollRunRequest,
)
from app.modules.hrm.presentation.validators import (
    resolve_hrm_branch_scope,
    validate_pay_month,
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

router = APIRouter(prefix="/api/admin/hrm", tags=["hrm"])


@router.get("/employees")
def list_employees(
    response: Response,
    branch_id: str | None = None,
    q: str | None = None,
    status: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
) -> list[dict[str, Any]]:
    try:
        effective_branch = resolve_hrm_branch_scope(principal, ctx.slug, branch_id)
        items, total_count = HrmApplicationService().list_employees_paginated(
            ctx,
            branch_id=effective_branch,
            q=q,
            status=status,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/employees/{employee_id}")
def get_employee(
    employee_id: UUID,
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
) -> dict[str, Any]:
    service = HrmApplicationService()
    try:
        existing_branch_id = service.get_employee_branch_id(ctx, employee_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, existing_branch_id)
    try:
        return service.get_employee(ctx, employee_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/employees", status_code=201)
def create_employee(
    body: EmployeeCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
) -> dict[str, Any]:
    data = body.model_dump()
    try:
        data["branch_id"] = resolve_hrm_branch_scope(principal, ctx.slug, body.branch_id)
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/hrm/employees",
            data,
            response,
            lambda: HrmApplicationService().create_employee(ctx, data),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/employees/{employee_id}")
def update_employee(
    employee_id: UUID,
    body: EmployeeUpdateRequest,
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
) -> dict[str, Any]:
    service = HrmApplicationService()
    try:
        existing_branch_id = service.get_employee_branch_id(ctx, employee_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, existing_branch_id)
    data = body.model_dump(exclude_unset=True)
    if data.get("branch_id") is not None:
        enforce_branch_scope(principal, ctx.slug, data["branch_id"])
    try:
        return service.update_employee(ctx, employee_id, data)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/employees/{employee_id}", status_code=204)
def delete_employee(
    employee_id: UUID,
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
) -> Response:
    service = HrmApplicationService()
    try:
        existing_branch_id = service.get_employee_branch_id(ctx, employee_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, existing_branch_id)
    try:
        service.delete_employee(ctx, employee_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)


@router.get("/payroll")
def list_payroll_runs(
    response: Response,
    branch_id: str | None = None,
    pay_month: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
) -> list[dict[str, Any]]:
    try:
        effective_branch = resolve_hrm_branch_scope(principal, ctx.slug, branch_id)
        items, total_count = HrmApplicationService().list_payroll_runs_paginated(
            ctx,
            branch_id=effective_branch,
            pay_month=pay_month,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.post("/payroll/run", status_code=201)
def run_monthly_payroll(
    body: PayrollRunRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.HRM_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.HRM)),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        effective_branch = resolve_hrm_branch_scope(principal, ctx.slug, body.branch_id)
        payload["branch_id"] = effective_branch
        validate_pay_month(body.pay_month)
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/hrm/payroll/run",
            payload,
            response,
            lambda: HrmApplicationService().run_monthly_payroll(
                ctx,
                pay_month=body.pay_month,
                branch_id=effective_branch,
                principal=principal,
            ),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
