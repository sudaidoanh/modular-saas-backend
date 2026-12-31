from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile

from app.modules.async_jobs.application.service import AsyncJobsApplicationService
from app.modules.async_jobs.presentation.validators import validate_csv_upload
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, ModuleKey, Permission
from app.shared_kernel.domain.exceptions import AuthorizationError, DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    get_mail_adapter,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/jobs", tags=["async_jobs"])


@router.post("/import-products", status_code=202)
async def import_products(
    file: UploadFile = File(...),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.JOBS_IMPORT)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    raw_bytes = await file.read()
    try:
        validated_csv, clean_filename = validate_csv_upload(raw_bytes, file.filename)
        return AsyncJobsApplicationService(cloud, mail).enqueue_product_import(
            ctx, validated_csv, clean_filename, principal.email
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/export-orders", status_code=202)
def export_orders(
    principal: AuthPrincipal = Depends(require_company_permission(Permission.JOBS_EXPORT)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    return AsyncJobsApplicationService(cloud, mail).enqueue_order_export(ctx, principal.email)


@router.post("/process")
def process_jobs(
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    if not (
        principal.can(ctx.slug, Permission.JOBS_IMPORT)
        or principal.can(ctx.slug, Permission.JOBS_EXPORT)
    ):
        raise_http_from_domain(
            AuthorizationError("Forbidden: missing jobs:import or jobs:export permission")
        )
    return AsyncJobsApplicationService(cloud, mail).process_pending(ctx)


@router.get("")
def list_jobs(
    response: Response,
    status: str | None = None,
    job_type: str | None = None,
    request_id: str | None = Query(default=None),
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    body, total_count = AsyncJobsApplicationService(cloud, mail).list_jobs_paginated(
        ctx,
        status=status,
        job_type=job_type,
        request_id=request_id,
        page=page,
        page_size=page_size,
    )
    response.headers["X-Total-Count"] = str(total_count)
    return body


@router.get("/{job_id}/download")
def download_export(
    job_id: UUID,
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.JOBS_EXPORT)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> Response:
    try:
        filename, data = AsyncJobsApplicationService(cloud, mail).download_export(ctx, job_id)
        return Response(
            content=data,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
