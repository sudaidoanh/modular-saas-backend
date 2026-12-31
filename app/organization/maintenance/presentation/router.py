from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Response

from app.organization.maintenance.application.service import MaintenanceApplicationService
from app.organization.maintenance.presentation.schemas import (
    AccessRequestApproveRequest,
    AccessRequestCreateRequest,
    AccessRequestReviewNoteRequest,
    TechnicianCreateRequest,
    TechnicianExpiryUpdateRequest,
)
from app.organization.maintenance.presentation.validators import (
    validate_technician_email_and_ttl,
    validate_traceable_module_code,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/maintenance", tags=["maintenance"])


@router.get("/technicians")
def list_technicians(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_MANAGE)),
) -> list[dict[str, Any]]:
    try:
        return MaintenanceApplicationService().list_technicians(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/technicians", status_code=201)
def create_technician(
    body: TechnicianCreateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_MANAGE)),
) -> dict[str, Any]:
    try:
        validate_technician_email_and_ttl(body.email, body.full_name, body.ttl_days)
        return MaintenanceApplicationService().create_technician(
            ctx,
            principal,
            email=body.email,
            full_name=body.full_name,
            password=body.password,
            ttl_days=body.ttl_days,
            notes=body.notes,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/technicians/{user_id}/expiry")
def update_technician_expiry(
    user_id: UUID,
    body: TechnicianExpiryUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_MANAGE)),
) -> dict[str, Any]:
    try:
        return MaintenanceApplicationService().update_technician_expiry(
            ctx,
            principal,
            user_id,
            ttl_days=body.ttl_days,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/technicians/{user_id}/revoke")
def revoke_technician(
    user_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_MANAGE)),
) -> dict[str, Any]:
    try:
        return MaintenanceApplicationService().revoke_technician(ctx, principal, user_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/requests")
def list_access_requests(
    response: Response,
    status: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_TRACE)),
) -> list[dict[str, Any]]:
    try:
        items, total = MaintenanceApplicationService().list_requests(
            ctx,
            principal,
            status=status,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.post("/requests", status_code=201)
def create_access_request(
    body: AccessRequestCreateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_TRACE)),
) -> dict[str, Any]:
    try:
        module_code = validate_traceable_module_code(body.module_code)
        return MaintenanceApplicationService().create_access_request(
            ctx,
            principal,
            module_code=module_code,
            reason=body.reason,
            requested_duration_hours=body.requested_duration_hours,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/requests/{request_id}/approve")
def approve_access_request(
    request_id: UUID,
    body: AccessRequestApproveRequest = Body(default_factory=AccessRequestApproveRequest),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_MANAGE)),
) -> dict[str, Any]:
    try:
        return MaintenanceApplicationService().approve_access_request(
            ctx,
            principal,
            request_id,
            duration_hours=body.duration_hours,
            review_note=body.review_note,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/requests/{request_id}/reject")
def reject_access_request(
    request_id: UUID,
    body: AccessRequestReviewNoteRequest = Body(default_factory=AccessRequestReviewNoteRequest),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_MANAGE)),
) -> dict[str, Any]:
    try:
        return MaintenanceApplicationService().reject_access_request(
            ctx,
            principal,
            request_id,
            review_note=body.review_note,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/requests/{request_id}/revoke")
def revoke_access_request(
    request_id: UUID,
    body: AccessRequestReviewNoteRequest = Body(default_factory=AccessRequestReviewNoteRequest),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_MANAGE)),
) -> dict[str, Any]:
    try:
        return MaintenanceApplicationService().revoke_access_request(
            ctx,
            principal,
            request_id,
            review_note=body.review_note,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/trace/{module_code}/data")
def trace_module_data(
    module_code: str,
    limit: int = Query(default=50, ge=1, le=100),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_TRACE)),
) -> dict[str, Any]:
    try:
        clean_module = validate_traceable_module_code(module_code)
        return MaintenanceApplicationService().trace_module_data(
            ctx,
            principal,
            clean_module,
            limit=limit,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/trace/{module_code}/logs")
def trace_module_logs(
    module_code: str,
    limit: int = Query(default=50, ge=1, le=100),
    request_id: str | None = Query(default=None),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.MAINTENANCE_TRACE)),
) -> dict[str, Any]:
    try:
        clean_module = validate_traceable_module_code(module_code)
        return MaintenanceApplicationService().trace_module_logs(
            ctx,
            principal,
            clean_module,
            limit=limit,
            request_id=request_id,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
