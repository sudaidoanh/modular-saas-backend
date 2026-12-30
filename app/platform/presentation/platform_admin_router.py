from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from app.platform.application.service import PlatformApplicationService
from app.platform.presentation.schemas import (
    CompanyStatusUpdateRequest,
    MarkOverdueRequest,
    MonthlyCloseRequest,
    PlanUpdateRequest,
    ProvisionCompanyRequest,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, Role
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    require_platform_admin,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter()


@router.get("/api/directory")
def public_directory(cloud: CloudServices = Depends(get_cloud_services)) -> dict[str, Any]:
    return PlatformApplicationService().get_public_directory(
        cloud_provider=cloud.provider,
        mailpit_ui_url=get_settings().mailpit_ui_url,
    )


@router.get("/api/platform/overview")
def platform_overview(
    _admin: AuthPrincipal = Depends(require_platform_admin),
    cloud: CloudServices = Depends(get_cloud_services),
) -> dict[str, Any]:
    return PlatformApplicationService().get_platform_overview(cloud_provider=cloud.provider)


@router.get("/api/platform/companies")
def list_platform_companies(
    response: Response,
    q: str | None = None,
    status: str | None = None,
    plan_code: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> list[dict[str, Any]]:
    items, total_count = PlatformApplicationService().list_companies_paginated(
        q=q,
        status=status,
        plan_code=plan_code,
        page=page,
        page_size=page_size,
    )
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.post("/api/platform/companies", status_code=201)
def provision_company(
    body: ProvisionCompanyRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/platform/companies",
            payload,
            response,
            lambda: PlatformApplicationService().provision_company(
                slug=body.slug,
                name=body.name,
                industry=body.industry,
                owner_email=body.owner_email,
                plan_code=body.plan_code,
            ),
            ctx=None,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/platform/companies/{company_id}/status")
def update_company_status(
    company_id: UUID,
    body: CompanyStatusUpdateRequest,
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        return PlatformApplicationService().update_company_status(
            company_id, body.status, expected_version=body.version_lock
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/platform/plans/{plan_code}")
def update_plan(
    plan_code: str,
    body: PlanUpdateRequest,
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        return PlatformApplicationService().update_plan(
            plan_code, body.model_dump(exclude_unset=True)
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/platform/billing/close-month")
def trigger_platform_monthly_close(
    body: MonthlyCloseRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/platform/billing/close-month",
            payload,
            response,
            lambda: PlatformApplicationService().trigger_monthly_close(body.billing_month),
            ctx=None,
            success_status=200,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/platform/billing/mark-overdue")
def mark_overdue_billing_invoices(
    body: MarkOverdueRequest | None = None,
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    as_of = body.as_of_date if body else None
    return PlatformApplicationService().mark_overdue_invoices(as_of)


@router.get("/api/platform/migrations/status")
def platform_migrations_status(
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    return PlatformApplicationService().get_migrations_status()


@router.post("/api/platform/migrations/run")
def platform_migrations_run(
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    return PlatformApplicationService().run_migrations()


@router.get("/api/platform/ops/outbox-queues")
def platform_outbox_queues(
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    return PlatformApplicationService().get_outbox_queue_telemetry()


@router.get("/api/platform/notifications")
def list_platform_notifications(
    limit: int = Query(default=30, ge=1, le=50),
    admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    return PlatformApplicationService().list_platform_notifications(
        limit=limit,
        user_id=str(admin.user_id),
        role=Role.PLATFORM_ADMIN.value,
    )


@router.post("/api/platform/notifications/read-all")
def mark_platform_notifications_read(
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, int]:
    return PlatformApplicationService().mark_platform_notifications_read()
