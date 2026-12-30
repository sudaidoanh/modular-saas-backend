from __future__ import annotations

from typing import Any
from uuid import UUID

from app.modules.commerce.infrastructure.catalog_repository import SqlAlchemyCatalogRepository
from app.modules.commerce.infrastructure.order_repository import SqlAlchemyOrderRepository
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.exceptions import ForbiddenRoleError
from app.shared_kernel.domain.rules import apply_localized_fields, resolve_locale
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext

_PRODUCT_LOCALIZED_FIELDS: tuple[str, ...] = (
    "name",
    "description",
    "seo_title",
    "seo_description",
)
_WORKSPACE_LOCALIZED_FIELDS: tuple[str, ...] = (
    "brand_name",
    "tagline",
    "seo_title",
    "seo_description",
    "seo_keywords",
)


def _resolve_branch_scope(
    principal: AuthPrincipal,
    company_slug: str,
    target_branch_id: str | None,
) -> str | None:
    scope = principal.branch_scope_for(company_slug)
    if scope is None:
        return target_branch_id
    if target_branch_id is None:
        return scope
    if str(target_branch_id) != str(scope):
        raise ForbiddenRoleError(
            f"Forbidden: user is scoped to branch '{scope}' and "
            f"cannot access branch '{target_branch_id}'"
        )
    return scope


def _assert_product_branch_mutable(
    principal: AuthPrincipal,
    company_slug: str,
    product_branch_id: str | None,
) -> None:
    scope = principal.branch_scope_for(company_slug)
    if scope is not None and product_branch_id is None:
        raise ForbiddenRoleError(
            f"Forbidden: user is scoped to branch '{scope}' and cannot modify company-wide products"
        )
    _resolve_branch_scope(principal, company_slug, product_branch_id)


class CommerceApplicationService:
    def __init__(
        self,
        catalog: SqlAlchemyCatalogRepository | None = None,
        orders: SqlAlchemyOrderRepository | None = None,
        workspaces: SqlAlchemyWorkspaceRepository | None = None,
    ) -> None:
        self._catalog = catalog or SqlAlchemyCatalogRepository()
        self._orders = orders or SqlAlchemyOrderRepository()
        self._workspaces = workspaces or SqlAlchemyWorkspaceRepository()

    def get_public_product_detail(
        self,
        ctx: CompanyContext,
        sku: str,
        *,
        lang: str | None = None,
        accept_language: str | None = None,
    ) -> dict[str, Any]:
        resolved = resolve_locale(lang, accept_language)
        product, branch_stock = self._catalog.get_public_product_by_sku(ctx, sku)
        ui_config = self._workspaces.get_ui_config(ctx)
        return {
            "company": {
                "id": str(ctx.company_id),
                "slug": ctx.slug,
                "name": ctx.name,
                "industry": ctx.industry,
                "schema_name": ctx.schema_name,
                "plan_code": ctx.plan_code,
                "enabled_modules": sorted(m.value for m in ctx.enabled_modules),
            },
            "ui_config": apply_localized_fields(ui_config, resolved, _WORKSPACE_LOCALIZED_FIELDS),
            "product": apply_localized_fields(product, resolved, _PRODUCT_LOCALIZED_FIELDS),
            "branch_stock": branch_stock,
        }

    def list_categories(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return self._catalog.list_categories(ctx)

    def list_categories_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        is_visible: bool | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._catalog.list_categories_paginated(
            ctx,
            q=q,
            is_visible=is_visible,
            page=page,
            page_size=page_size,
        )

    def get_category(self, ctx: CompanyContext, category_id: UUID) -> dict[str, Any]:
        return self._catalog.get_category(ctx, category_id)

    def create_category(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        return self._catalog.create_category(ctx, data)

    def update_category(
        self, ctx: CompanyContext, category_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        return self._catalog.update_category(ctx, category_id, data)

    def delete_category(self, ctx: CompanyContext, category_id: UUID) -> None:
        self._catalog.delete_category(ctx, category_id)

    def list_products_paginated(
        self,
        ctx: CompanyContext,
        *,
        category_slug: str | None = None,
        category_id: str | None = None,
        branch_id: str | None = None,
        q: str | None = None,
        active_only: bool = False,
        page: int = 1,
        page_size: int = 50,
        principal: AuthPrincipal | None = None,
        lang: str | None = None,
        accept_language: str | None = None,
        localize: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        effective_branch = (
            _resolve_branch_scope(principal, ctx.slug, branch_id)
            if principal is not None
            else branch_id
        )
        items, total = self._catalog.list_products_paginated(
            ctx,
            category_slug=category_slug,
            category_id=category_id,
            branch_id=effective_branch,
            q=q,
            active_only=active_only,
            page=page,
            page_size=page_size,
        )
        if localize:
            resolved = resolve_locale(lang, accept_language)
            items = [
                apply_localized_fields(item, resolved, _PRODUCT_LOCALIZED_FIELDS) for item in items
            ]
        return items, total

    def get_product_branch_id(self, ctx: CompanyContext, product_id: UUID) -> str | None:
        return self._catalog.get_product_branch_id(ctx, product_id)

    def get_product(self, ctx: CompanyContext, product_id: UUID) -> dict[str, Any]:
        return self._catalog.get_product(ctx, product_id)

    def create_product(
        self,
        ctx: CompanyContext,
        data: dict[str, Any],
        *,
        principal: AuthPrincipal | None = None,
    ) -> dict[str, Any]:
        payload = dict(data)
        if principal is not None:
            payload["branch_id"] = _resolve_branch_scope(
                principal, ctx.slug, payload.get("branch_id")
            )
        return self._catalog.create_product(ctx, payload)

    def update_product(
        self,
        ctx: CompanyContext,
        product_id: UUID,
        data: dict[str, Any],
        *,
        principal: AuthPrincipal | None = None,
    ) -> dict[str, Any]:
        if principal is not None:
            existing_branch_id = self._catalog.get_product_branch_id(ctx, product_id)
            _assert_product_branch_mutable(principal, ctx.slug, existing_branch_id)
            if "branch_id" in data:
                _assert_product_branch_mutable(principal, ctx.slug, data["branch_id"])
        return self._catalog.update_product(ctx, product_id, data)

    def delete_product(
        self,
        ctx: CompanyContext,
        product_id: UUID,
        *,
        principal: AuthPrincipal | None = None,
    ) -> None:
        if principal is not None:
            existing_branch_id = self._catalog.get_product_branch_id(ctx, product_id)
            _assert_product_branch_mutable(principal, ctx.slug, existing_branch_id)
        self._catalog.delete_product(ctx, product_id)

    def create_order(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None,
        customer_name: str,
        customer_email: str,
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self._orders.create_order(
            ctx,
            branch_id=branch_id,
            customer_name=customer_name,
            customer_email=customer_email,
            items=items,
        )

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
        principal: AuthPrincipal | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        effective_branch = (
            _resolve_branch_scope(principal, ctx.slug, branch_id)
            if principal is not None
            else branch_id
        )
        return self._orders.list_orders_paginated(
            ctx,
            branch_id=effective_branch,
            q=q,
            status=status,
            page=page,
            page_size=page_size,
        )

    def get_order_branch_id(self, ctx: CompanyContext, order_id: UUID) -> str:
        return self._orders.get_order_branch_id(ctx, order_id)

    def get_order_detail(self, ctx: CompanyContext, order_id: UUID) -> dict[str, Any]:
        return self._orders.get_order_detail(ctx, order_id)

    def update_order_status(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        status: str,
        notes: str | None = None,
        *,
        expected_version: int | None = None,
        principal: AuthPrincipal | None = None,
    ) -> dict[str, Any]:
        if principal is not None:
            existing_branch_id = self._orders.get_order_branch_id(ctx, order_id)
            _resolve_branch_scope(principal, ctx.slug, existing_branch_id)
        return self._orders.update_order_status(
            ctx, order_id, status, notes=notes, expected_version=expected_version
        )

    def refund_order(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        *,
        amount_cents: int,
        reason: str,
        restock_items: bool,
        principal: AuthPrincipal,
    ) -> dict[str, Any]:
        order_branch_id = self._orders.get_order_branch_id(ctx, order_id)
        _resolve_branch_scope(principal, ctx.slug, order_branch_id)
        role = principal.role_for_company(ctx.slug)
        return self._orders.refund_order(
            ctx=ctx,
            order_id=order_id,
            amount_cents=amount_cents,
            reason=reason,
            restock_items=restock_items,
            refunded_by_email=principal.email,
            actor_role=role.value if role else "",
        )

    def list_order_refunds(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        *,
        principal: AuthPrincipal | None = None,
    ) -> list[dict[str, Any]]:
        if principal is not None:
            order_branch_id = self._orders.get_order_branch_id(ctx, order_id)
            _resolve_branch_scope(principal, ctx.slug, order_branch_id)
        return self._orders.list_order_refunds(ctx, order_id)
