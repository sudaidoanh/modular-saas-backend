from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from app.modules.lookup.application.service import LookupApplicationService
from app.modules.lookup.presentation.schemas import (
    LookupOrderCreateRequest,
    LookupRecordCreateRequest,
    LookupRecordUpdateRequest,
)
from app.modules.lookup.presentation.validators import validate_lookup_update_payload
from app.shared_kernel.domain.constants import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE,
    MAX_PAGE_SIZE,
    ModuleKey,
    Permission,
)
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter(tags=["lookup"])


@router.get("/api/public/lookup")
def list_lookup_previews(
    response: Response,
    q: str | None = None,
    category: str | None = None,
    lang: str | None = None,
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
) -> list[dict[str, Any]]:
    items, total_count = LookupApplicationService().list_public_previews_paginated(
        ctx,
        q=q,
        category=category,
        page=page,
        page_size=page_size,
        lang=lang,
        accept_language=accept_language,
    )
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.post("/api/public/lookup/orders", status_code=201)
def create_lookup_order(
    body: LookupOrderCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/public/lookup/orders",
            payload,
            response,
            lambda: LookupApplicationService().create_paid_lookup_order(
                ctx,
                record_code=body.record_code,
                requester_email=body.requester_email,
            ),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/lookup/records")
def list_admin_lookup_records(
    response: Response,
    q: str | None = None,
    category: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LOOKUP_MANAGE)),
) -> list[dict[str, Any]]:
    items, total_count = LookupApplicationService().list_admin_records_paginated(
        ctx,
        q=q,
        category=category,
        page=page,
        page_size=page_size,
    )
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/api/admin/lookup/records/{record_id}")
@router.get("/api/admin/lookup/{record_id}", include_in_schema=False)
def get_admin_lookup_record(
    record_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LOOKUP_MANAGE)),
) -> dict[str, Any]:
    try:
        return LookupApplicationService().get_admin_record(ctx, record_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/lookup/records", status_code=201)
def create_lookup_record(
    body: LookupRecordCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LOOKUP_MANAGE)),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/lookup/records",
            payload,
            response,
            lambda: LookupApplicationService().create_record(ctx, payload),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/admin/lookup/records/{record_id}")
def update_lookup_record(
    record_id: UUID,
    body: LookupRecordUpdateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LOOKUP_MANAGE)),
) -> dict[str, Any]:
    try:
        payload = validate_lookup_update_payload(body.model_dump(exclude_unset=True))
        return LookupApplicationService().update_record(ctx, record_id, payload)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/lookup/records/{record_id}", status_code=204)
def delete_lookup_record(
    record_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LOOKUP_MANAGE)),
) -> Response:
    try:
        LookupApplicationService().delete_record(ctx, record_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)
