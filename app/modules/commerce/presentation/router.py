from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.organization.branches.presentation.router import SqlAlchemyBranchRepository
from app.shared_kernel.domain.constants import (
    DEFAULT_CURRENCY,
    ModuleKey,
    OrderStatus,
    PaymentStatus,
    Permission,
)
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    DomainError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["commerce"])


class CategoryCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    slug: str = Field(..., min_length=2, max_length=80)
    description: str = ""
    icon: str = "tag"
    sort_order: int = 0
    is_visible: bool = True


class ProductCreateRequest(BaseModel):
    sku: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=2, max_length=160)
    description: str = ""
    branch_id: str | None = None
    category_id: str | None = None
    price_cents: int = Field(..., ge=0)
    stock_qty: int = Field(default=10, ge=0)


class OrderItemInput(BaseModel):
    product_id: str
    quantity: int = Field(..., ge=1)


class OrderCreateRequest(BaseModel):
    branch_id: str | None = None
    customer_name: str = Field(..., min_length=2, max_length=120)
    customer_email: str = Field(..., min_length=4, max_length=160)
    items: list[OrderItemInput]


class OrderStatusUpdateRequest(BaseModel):
    status: str
    notes: str | None = None


class SqlAlchemyCommerceRepository:
    def list_categories(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, name, slug, description, icon, sort_order, is_visible "
                        "FROM categories ORDER BY sort_order ASC, name ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [{**dict(r), "id": str(r["id"])} for r in rows]

    def create_category(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        cid = uuid4()
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO categories "
                        "(id, company_id, name, slug, description, icon, sort_order, is_visible) "
                        "VALUES (:id, :cid, :name, :slug, :desc, :icon, :sort, :vis)"
                    ),
                    {
                        "id": cid,
                        "cid": ctx.company_id,
                        "name": str(data["name"]).strip(),
                        "slug": str(data["slug"]).strip().lower(),
                        "desc": str(data.get("description", "")),
                        "icon": str(data.get("icon", "tag")),
                        "sort": int(data.get("sort_order", 0)),
                        "vis": bool(data.get("is_visible", True)),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Category slug '{data['slug']}' already exists") from exc
        return {**data, "id": str(cid)}

    def delete_category(self, ctx: CompanyContext, category_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(text("DELETE FROM categories WHERE id = :id"), {"id": category_id})
            if res.rowcount == 0:
                raise NotFoundError("Category not found")

    def list_products(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        branch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT p.id, p.branch_id, b.name AS branch_name, p.category_id, "
            "c.name AS category_name, c.slug AS category_slug, p.sku, p.name, p.description, "
            "p.price_cents, p.currency, p.stock_qty, p.image_url, p.is_active "
            "FROM products p "
            "LEFT JOIN categories c ON c.id = p.category_id "
            "LEFT JOIN branches b ON b.id = p.branch_id WHERE 1=1 "
        )
        params: dict[str, Any] = {}
        if category_slug:
            query += "AND c.slug = :cslug "
            params["cslug"] = category_slug
        if branch_id:
            query += "AND (p.branch_id = :bid OR p.branch_id IS NULL) "
            params["bid"] = UUID(branch_id)
        query += "ORDER BY p.created_at DESC"
        with company_session(ctx) as conn:
            rows = conn.execute(text(query), params).mappings().all()
            return [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]) if r["branch_id"] else None,
                    "category_id": str(r["category_id"]) if r["category_id"] else None,
                }
                for r in rows
            ]

    def create_product(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        pid = uuid4()
        cat_id = UUID(str(data["category_id"])) if data.get("category_id") else None
        branch_id = UUID(str(data["branch_id"])) if data.get("branch_id") else None
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO products (id, company_id, branch_id, category_id, sku, name, "
                        "description, price_cents, stock_qty) "
                        "VALUES (:id, :cid, :bid, :catid, :sku, :name, :desc, :price, :stock)"
                    ),
                    {
                        "id": pid,
                        "cid": ctx.company_id,
                        "bid": branch_id,
                        "catid": cat_id,
                        "sku": str(data["sku"]).strip().upper(),
                        "name": str(data["name"]).strip(),
                        "desc": str(data.get("description", "")),
                        "price": int(data["price_cents"]),
                        "stock": int(data.get("stock_qty", 10)),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"SKU '{data['sku']}' already exists") from exc
        return {**data, "id": str(pid)}

    def delete_product(self, ctx: CompanyContext, product_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(text("DELETE FROM products WHERE id = :id"), {"id": product_id})
            if res.rowcount == 0:
                raise NotFoundError("Product not found")

    def create_order(
        self,
        ctx: CompanyContext,
        branch_id: str | None,
        customer_name: str,
        customer_email: str,
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not items:
            raise ValidationError("Order must contain at least one item")
        resolved_branch = (
            UUID(branch_id)
            if branch_id
            else SqlAlchemyBranchRepository().get_default_branch_id(ctx)
        )
        order_id = uuid4()
        order_number = f"ORD-{ctx.slug[:4].upper()}-{str(order_id)[:6].upper()}"
        intent_id = f"pi_order_{str(uuid4())[:12]}"

        with company_session(ctx) as conn:
            total_cents = 0
            resolved: list[dict[str, Any]] = []
            for item in items:
                qty = int(item["quantity"])
                prod = (
                    conn.execute(
                        text(
                            "SELECT id, name, sku, price_cents, stock_qty "
                            "FROM products WHERE id = :pid"
                        ),
                        {"pid": UUID(str(item["product_id"]))},
                    )
                    .mappings()
                    .first()
                )
                if not prod:
                    raise NotFoundError(f"Product {item['product_id']} not found")
                if int(prod["stock_qty"]) < qty:
                    raise ValidationError(f"Insufficient stock for {prod['name']}")
                total_cents += int(prod["price_cents"]) * qty
                resolved.append(
                    {
                        "id": uuid4(),
                        "product_id": prod["id"],
                        "product_name": prod["name"],
                        "sku": prod["sku"],
                        "quantity": qty,
                        "unit_price_cents": int(prod["price_cents"]),
                    }
                )

            conn.execute(
                text(
                    "INSERT INTO orders (id, company_id, branch_id, order_number, customer_email, "
                    "customer_name, status, payment_status, total_cents) "
                    "VALUES (:id, :cid, :bid, :num, :email, :cname, :st, :pst, :total)"
                ),
                {
                    "id": order_id,
                    "cid": ctx.company_id,
                    "bid": resolved_branch,
                    "num": order_number,
                    "email": customer_email.strip(),
                    "cname": customer_name.strip(),
                    "st": OrderStatus.PENDING_PAYMENT.value,
                    "pst": PaymentStatus.UNPAID.value,
                    "total": total_cents,
                },
            )
            for ri in resolved:
                conn.execute(
                    text(
                        "INSERT INTO order_items (id, company_id, order_id, product_id, "
                        "product_name, sku, quantity, unit_price_cents) "
                        "VALUES (:id, :cid, :oid, :pid, :pname, :sku, :qty, :price)"
                    ),
                    {
                        "id": ri["id"],
                        "cid": ctx.company_id,
                        "oid": order_id,
                        "pid": ri["product_id"],
                        "pname": ri["product_name"],
                        "sku": ri["sku"],
                        "qty": ri["quantity"],
                        "price": ri["unit_price_cents"],
                    },
                )
                conn.execute(
                    text("UPDATE products SET stock_qty = stock_qty - :qty WHERE id = :pid"),
                    {"qty": ri["quantity"], "pid": ri["product_id"]},
                )

        return {
            "order_id": str(order_id),
            "branch_id": str(resolved_branch),
            "order_number": order_number,
            "intent_id": intent_id,
            "total_cents": total_cents,
            "currency": DEFAULT_CURRENCY,
            "status": OrderStatus.PENDING_PAYMENT.value,
            "payment_status": PaymentStatus.UNPAID.value,
            "customer_email": customer_email.strip(),
            "customer_name": customer_name.strip(),
        }

    def list_orders(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, o.customer_email, "
            "o.customer_name, o.status, o.payment_status, o.total_cents, o.commission_cents, "
            "o.currency, o.notes, o.created_at "
            "FROM orders o JOIN branches b ON b.id = o.branch_id "
        )
        params: dict[str, Any] = {}
        if branch_id:
            query += "WHERE o.branch_id = :bid "
            params["bid"] = UUID(branch_id)
        query += "ORDER BY o.created_at DESC"
        with company_session(ctx) as conn:
            rows = conn.execute(text(query), params).mappings().all()
            return [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]

    def update_order_status(
        self, ctx: CompanyContext, order_id: UUID, status: str, notes: str | None = None
    ) -> dict[str, Any]:
        if status not in {s.value for s in OrderStatus}:
            raise ValidationError(f"Invalid order status '{status}'")
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "UPDATE orders SET status = :st, notes = COALESCE(:notes, notes), "
                        "updated_at = NOW() WHERE id = :oid "
                        "RETURNING id, order_number, status, payment_status, total_cents, notes"
                    ),
                    {"st": status, "notes": notes, "oid": order_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Order not found")
            return {**dict(row), "id": str(row["id"])}


@router.post("/api/storefront/orders", status_code=201)
def create_storefront_order(
    body: OrderCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyCommerceRepository().create_order(
            ctx,
            branch_id=body.branch_id,
            customer_name=body.customer_name,
            customer_email=body.customer_email,
            items=[i.model_dump() for i in body.items],
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/categories")
def list_categories(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
) -> list[dict[str, Any]]:
    return SqlAlchemyCommerceRepository().list_categories(ctx)


@router.post("/api/admin/categories", status_code=201)
def create_category(
    body: CategoryCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyCommerceRepository().create_category(ctx, body.model_dump())
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/categories/{category_id}", status_code=204)
def delete_category(
    category_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> Response:
    try:
        SqlAlchemyCommerceRepository().delete_category(ctx, category_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)


@router.get("/api/admin/products")
def list_products(
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
) -> list[dict[str, Any]]:
    return SqlAlchemyCommerceRepository().list_products(ctx, branch_id=branch_id)


@router.post("/api/admin/products", status_code=201)
def create_product(
    body: ProductCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyCommerceRepository().create_product(ctx, body.model_dump())
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/products/{product_id}", status_code=204)
def delete_product(
    product_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> Response:
    try:
        SqlAlchemyCommerceRepository().delete_product(ctx, product_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)


@router.get("/api/admin/orders")
def list_orders(
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_READ)),
) -> list[dict[str, Any]]:
    effective_branch = principal.branch_scope_for(ctx.slug) or branch_id
    return SqlAlchemyCommerceRepository().list_orders(ctx, branch_id=effective_branch)


@router.patch("/api/admin/orders/{order_id}/status")
def update_order_status(
    order_id: UUID,
    body: OrderStatusUpdateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_MANAGE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyCommerceRepository().update_order_status(
            ctx, order_id, body.status, body.notes
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
