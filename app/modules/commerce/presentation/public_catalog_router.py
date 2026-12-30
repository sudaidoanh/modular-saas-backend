from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Response

from app.modules.commerce.application.service import CommerceApplicationService
from app.shared_kernel.domain.constants import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE,
    MAX_PAGE_SIZE,
    ModuleKey,
)
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.presentation.dependencies import require_module_enabled
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter()


@router.get("/api/public/catalog")
def list_public_catalog(
    response: Response,
    category: str | None = None,
    branch_id: str | None = None,
    q: str | None = None,
    lang: str | None = None,
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> list[dict[str, Any]]:
    try:
        items, total_count = CommerceApplicationService().list_products_paginated(
            ctx,
            category_slug=category,
            branch_id=branch_id,
            q=q,
            active_only=True,
            page=page,
            page_size=page_size,
            lang=lang,
            accept_language=accept_language,
            localize=True,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/api/public/products/{sku}")
def get_public_product_detail(
    sku: str,
    lang: str | None = None,
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    try:
        return CommerceApplicationService().get_public_product_detail(
            ctx,
            sku,
            lang=lang,
            accept_language=accept_language,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
