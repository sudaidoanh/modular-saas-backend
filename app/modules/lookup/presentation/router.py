from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.modules.lookup.application.service import LookupApplicationService
from app.modules.lookup.presentation.schemas import (
    LookupOrderCreateRequest,
    LookupRecordCreateRequest,
    LookupRecordUpdateRequest,
)
from app.modules.lookup.presentation.validators import validate_lookup_update_payload
from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["lookup"])


@router.get("/api/public/lookup")
def list_lookup_previews(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
) -> list[dict[str, Any]]:
    return LookupApplicationService().list_public_previews(ctx)


@router.post("/api/public/lookup/orders", status_code=201)
def create_lookup_order(
    body: LookupOrderCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
) -> dict[str, Any]:
    try:
        return LookupApplicationService().create_paid_lookup_order(
            ctx,
            record_code=body.record_code,
            requester_email=body.requester_email,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/lookup/records")
def list_admin_lookup_records(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LOOKUP_MANAGE)),
) -> list[dict[str, Any]]:
    return LookupApplicationService().list_admin_records(ctx)


@router.post("/api/admin/lookup/records", status_code=201)
def create_lookup_record(
    body: LookupRecordCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LOOKUP_MANAGE)),
) -> dict[str, Any]:
    try:
        return LookupApplicationService().create_record(ctx, body.model_dump())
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
