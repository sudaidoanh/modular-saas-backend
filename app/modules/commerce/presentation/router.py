from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from app.modules.accounting.infrastructure.repository import SqlAlchemyAccountingRepository
from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.organization.branches.presentation.router import SqlAlchemyBranchRepository
from app.platform.billing.infrastructure.repository import (
    SqlAlchemyBillingRepository,
    calculate_commission_cents,
)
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
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    get_mail_adapter,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["commerce"])
logger = logging.getLogger(__name__)


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def _assert_product_branch_mutable(
    principal: AuthPrincipal,
    company_slug: str,
    product_branch_id: str | None,
) -> None:
    scope = principal.branch_scope_for(company_slug)
    if scope is not None and product_branch_id is None:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Forbidden: user is scoped to branch '{scope}' and "
                "cannot modify company-wide products"
            ),
        )
    enforce_branch_scope(principal, company_slug, product_branch_id)


class CategoryCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    slug: str = Field(..., min_length=2, max_length=80)
    description: str = ""
    icon: str = "tag"
    sort_order: int = 0
    is_visible: bool = True


class CategoryUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=80)
    description: str | None = None
    sort_order: int | None = None
    is_visible: bool | None = None


class ProductCreateRequest(BaseModel):
    sku: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=2, max_length=160)
    description: str = ""
    branch_id: str | None = None
    category_id: str | None = None
    price_cents: int = Field(..., ge=0)
    stock_qty: int = Field(default=10, ge=0)


class ProductUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = None
    branch_id: str | None = None
    category_id: str | None = None
    price_cents: int | None = Field(default=None, ge=0)
    stock_qty: int | None = Field(default=None, ge=0)
    is_active: bool | None = None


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


class OrderRefundRequest(BaseModel):
    amount_cents: int = Field(..., gt=0)
    reason: str = Field(..., min_length=3, max_length=240)
    restock_items: bool = False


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

    def update_category(
        self, ctx: CompanyContext, category_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            with company_session(ctx) as conn:
                existing = (
                    conn.execute(
                        text(
                            "SELECT id, name, slug, description, icon, sort_order, is_visible "
                            "FROM categories WHERE id = :cat_id"
                        ),
                        {"cat_id": category_id},
                    )
                    .mappings()
                    .first()
                )
                if not existing:
                    raise NotFoundError("Category not found")

                set_clauses: list[str] = []
                params: dict[str, Any] = {"cat_id": category_id}

                if data.get("name") is not None:
                    clean_name = str(data["name"]).strip()
                    if len(clean_name) < 2:
                        raise ValidationError("Category name must be at least 2 characters")
                    set_clauses.append("name = :name_val")
                    params["name_val"] = clean_name

                if data.get("slug") is not None:
                    clean_slug = str(data["slug"]).strip().lower()
                    if len(clean_slug) < 2:
                        raise ValidationError("Category slug must be at least 2 characters")
                    set_clauses.append("slug = :slug_val")
                    params["slug_val"] = clean_slug

                if data.get("description") is not None:
                    set_clauses.append("description = :desc_val")
                    params["desc_val"] = str(data["description"])

                if data.get("sort_order") is not None:
                    set_clauses.append("sort_order = :sort_val")
                    params["sort_val"] = int(data["sort_order"])

                if data.get("is_visible") is not None:
                    set_clauses.append("is_visible = :vis_val")
                    params["vis_val"] = bool(data["is_visible"])

                if not set_clauses:
                    return {**dict(existing), "id": str(existing["id"])}

                updated = (
                    conn.execute(
                        text(
                            f"UPDATE categories SET {', '.join(set_clauses)} "
                            "WHERE id = :cat_id "
                            "RETURNING id, name, slug, description, icon, sort_order, is_visible"
                        ),
                        params,
                    )
                    .mappings()
                    .one()
                )
                return {**dict(updated), "id": str(updated["id"])}
        except IntegrityError as exc:
            raise ConflictError(f"Category slug '{data.get('slug')}' already exists") from exc

    def delete_category(self, ctx: CompanyContext, category_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(text("DELETE FROM categories WHERE id = :id"), {"id": category_id})
            if res.rowcount == 0:
                raise NotFoundError("Category not found")

    @staticmethod
    def _fetch_product_by_id(conn: Connection, product_id: UUID) -> dict[str, Any]:
        row = (
            conn.execute(
                text(
                    "SELECT p.id, p.branch_id, b.name AS branch_name, p.category_id, "
                    "c.name AS category_name, c.slug AS category_slug, p.sku, p.name, "
                    "p.description, p.price_cents, p.currency, p.stock_qty, p.image_url, "
                    "p.is_active "
                    "FROM products p "
                    "LEFT JOIN categories c ON c.id = p.category_id "
                    "LEFT JOIN branches b ON b.id = p.branch_id "
                    "WHERE p.id = :prod_id"
                ),
                {"prod_id": product_id},
            )
            .mappings()
            .first()
        )
        if not row:
            raise NotFoundError("Product not found")
        return {
            **dict(row),
            "id": str(row["id"]),
            "branch_id": str(row["branch_id"]) if row["branch_id"] else None,
            "category_id": str(row["category_id"]) if row["category_id"] else None,
        }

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
            params["bid"] = _parse_uuid(branch_id, "branch_id")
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

    def list_products_paginated(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        branch_id: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        from_clause = (
            "FROM products p "
            "LEFT JOIN categories c ON c.id = p.category_id "
            "LEFT JOIN branches b ON b.id = p.branch_id "
        )
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if category_slug:
            where_clauses.append("c.slug = :cslug")
            params["cslug"] = category_slug
        if branch_id:
            where_clauses.append("(p.branch_id = :bid OR p.branch_id IS NULL)")
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append("(p.name ILIKE :q_name OR p.sku ILIKE :q_sku)")
            params["q_name"] = pattern
            params["q_sku"] = pattern

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(text(f"SELECT COUNT(*) {from_clause}{where_sql}"), params).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT p.id, p.branch_id, b.name AS branch_name, p.category_id, "
                        "c.name AS category_name, c.slug AS category_slug, p.sku, p.name, "
                        "p.description, p.price_cents, p.currency, p.stock_qty, p.image_url, "
                        f"p.is_active {from_clause}{where_sql} "
                        "ORDER BY p.created_at DESC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            items = [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]) if r["branch_id"] else None,
                    "category_id": str(r["category_id"]) if r["category_id"] else None,
                }
                for r in rows
            ]
            return items, total_count

    def get_public_product_by_sku(
        self, ctx: CompanyContext, sku: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT p.id, p.branch_id, b.name AS branch_name, p.category_id, "
                        "c.name AS category_name, c.slug AS category_slug, p.sku, p.name, "
                        "p.description, p.price_cents, p.currency, p.stock_qty, p.image_url, "
                        "p.is_active, p.created_at "
                        "FROM products p "
                        "LEFT JOIN categories c ON c.id = p.category_id "
                        "LEFT JOIN branches b ON b.id = p.branch_id "
                        "WHERE upper(p.sku) = upper(:sku) AND p.is_active = TRUE"
                    ),
                    {"sku": sku.strip()},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError(f"Product '{sku}' not found")

            stock_rows = (
                conn.execute(
                    text(
                        "SELECT bi.branch_id, b.name AS branch_name, b.city, bi.stock_qty "
                        "FROM branch_inventory bi "
                        "JOIN branches b ON b.id = bi.branch_id "
                        "WHERE bi.product_id = :pid AND b.is_active = TRUE "
                        "ORDER BY b.is_headquarters DESC, b.name ASC"
                    ),
                    {"pid": row["id"]},
                )
                .mappings()
                .all()
            )
            product = {
                **dict(row),
                "id": str(row["id"]),
                "branch_id": str(row["branch_id"]) if row["branch_id"] else None,
                "category_id": str(row["category_id"]) if row["category_id"] else None,
                "created_at": row["created_at"].isoformat(),
            }
            branch_stock = [
                {
                    "branch_id": str(sr["branch_id"]),
                    "branch_name": str(sr["branch_name"]),
                    "city": str(sr["city"]),
                    "stock_qty": int(sr["stock_qty"]),
                }
                for sr in stock_rows
            ]
            return product, branch_stock

    def get_product_branch_id(self, ctx: CompanyContext, product_id: UUID) -> str | None:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text("SELECT branch_id FROM products WHERE id = :prod_id"),
                    {"prod_id": product_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Product not found")
            return str(row["branch_id"]) if row["branch_id"] is not None else None

    def create_product(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        pid = uuid4()
        cat_id = (
            _parse_uuid(str(data["category_id"]), "category_id")
            if data.get("category_id")
            else None
        )
        branch_id = (
            _parse_uuid(str(data["branch_id"]), "branch_id") if data.get("branch_id") else None
        )
        stock_qty = int(data.get("stock_qty", 10))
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
                        "stock": stock_qty,
                    },
                )
                inv_branch_id = branch_id
                if inv_branch_id is None:
                    default_branch = conn.execute(
                        text(
                            "SELECT id FROM branches "
                            "WHERE is_active = TRUE "
                            "ORDER BY is_headquarters DESC, created_at ASC LIMIT 1"
                        )
                    ).first()
                    if default_branch:
                        inv_branch_id = UUID(str(default_branch[0]))
                if inv_branch_id is not None:
                    conn.execute(
                        text(
                            "INSERT INTO branch_inventory "
                            "(id, company_id, branch_id, product_id, stock_qty) "
                            "VALUES (:id, :cid, :bid, :pid, :qty) "
                            "ON CONFLICT (branch_id, product_id) "
                            "DO UPDATE SET stock_qty = EXCLUDED.stock_qty, updated_at = NOW()"
                        ),
                        {
                            "id": uuid4(),
                            "cid": ctx.company_id,
                            "bid": inv_branch_id,
                            "pid": pid,
                            "qty": stock_qty,
                        },
                    )
        except IntegrityError as exc:
            raise ConflictError(f"SKU '{data['sku']}' already exists") from exc
        return {**data, "id": str(pid)}

    def update_product(
        self, ctx: CompanyContext, product_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            with company_session(ctx) as conn:
                existing = (
                    conn.execute(
                        text("SELECT id, branch_id FROM products WHERE id = :prod_id FOR UPDATE"),
                        {"prod_id": product_id},
                    )
                    .mappings()
                    .first()
                )
                if not existing:
                    raise NotFoundError("Product not found")

                target_branch: UUID | None = (
                    UUID(str(existing["branch_id"])) if existing["branch_id"] is not None else None
                )
                set_clauses: list[str] = []
                params: dict[str, Any] = {"prod_id": product_id}
                explicit_stock: int | None = None

                if data.get("name") is not None:
                    clean_name = str(data["name"]).strip()
                    if len(clean_name) < 2:
                        raise ValidationError("Product name must be at least 2 characters")
                    set_clauses.append("name = :name_val")
                    params["name_val"] = clean_name

                if data.get("description") is not None:
                    set_clauses.append("description = :desc_val")
                    params["desc_val"] = str(data["description"])

                if "branch_id" in data:
                    branch_val = (
                        _parse_uuid(str(data["branch_id"]), "branch_id")
                        if data["branch_id"] is not None
                        else None
                    )
                    set_clauses.append("branch_id = :branch_id_val")
                    params["branch_id_val"] = branch_val
                    target_branch = branch_val

                if "category_id" in data:
                    cat_val = (
                        _parse_uuid(str(data["category_id"]), "category_id")
                        if data["category_id"] is not None
                        else None
                    )
                    set_clauses.append("category_id = :category_id_val")
                    params["category_id_val"] = cat_val

                if data.get("price_cents") is not None:
                    price = int(data["price_cents"])
                    if price < 0:
                        raise ValidationError("price_cents must be >= 0")
                    set_clauses.append("price_cents = :price_val")
                    params["price_val"] = price

                if data.get("stock_qty") is not None:
                    stock = int(data["stock_qty"])
                    if stock < 0:
                        raise ValidationError("stock_qty must be >= 0")
                    set_clauses.append("stock_qty = :stock_val")
                    params["stock_val"] = stock
                    explicit_stock = stock

                if data.get("is_active") is not None:
                    set_clauses.append("is_active = :active_val")
                    params["active_val"] = bool(data["is_active"])

                if set_clauses:
                    conn.execute(
                        text(f"UPDATE products SET {', '.join(set_clauses)} WHERE id = :prod_id"),
                        params,
                    )

                if explicit_stock is not None and target_branch is not None:
                    conn.execute(
                        text(
                            "INSERT INTO branch_inventory "
                            "(id, company_id, branch_id, product_id, stock_qty, updated_at) "
                            "VALUES (:id, :cid, :bid, :pid, :qty, NOW()) "
                            "ON CONFLICT (branch_id, product_id) "
                            "DO UPDATE SET stock_qty = EXCLUDED.stock_qty, updated_at = NOW()"
                        ),
                        {
                            "id": uuid4(),
                            "cid": ctx.company_id,
                            "bid": target_branch,
                            "pid": product_id,
                            "qty": explicit_stock,
                        },
                    )
                    conn.execute(
                        text(
                            "UPDATE products "
                            "SET stock_qty = COALESCE("
                            "(SELECT SUM(stock_qty) FROM branch_inventory "
                            "WHERE product_id = :pid_sum), 0) "
                            "WHERE id = :pid_upd"
                        ),
                        {"pid_sum": product_id, "pid_upd": product_id},
                    )

                return self._fetch_product_by_id(conn, product_id)
        except IntegrityError as exc:
            raise ValidationError("Invalid branch_id or category_id reference") from exc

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
            _parse_uuid(branch_id, "branch_id")
            if branch_id
            else SqlAlchemyBranchRepository().get_default_branch_id(ctx)
        )
        parsed_items: list[tuple[UUID, int]] = []
        qty_by_product: dict[UUID, int] = {}
        for item in items:
            pid = _parse_uuid(str(item["product_id"]), "product_id")
            qty = int(item["quantity"])
            if qty < 1:
                raise ValidationError("Order item quantity must be at least 1")
            parsed_items.append((pid, qty))
            qty_by_product[pid] = qty_by_product.get(pid, 0) + qty

        order_id = uuid4()
        order_number = f"ORD-{ctx.slug[:4].upper()}-{str(order_id)[:6].upper()}"
        intent_id = f"pi_order_{str(uuid4())[:12]}"

        with company_session(ctx) as conn:
            prod_by_id: dict[UUID, Any] = {}
            has_branch_inv: dict[UUID, bool] = {}

            # Lock products and branch_inventory in deterministic UUID order to prevent deadlocks
            for pid in sorted(qty_by_product.keys()):
                needed_qty = qty_by_product[pid]
                prod = (
                    conn.execute(
                        text(
                            "SELECT id, name, sku, price_cents, stock_qty "
                            "FROM products WHERE id = :pid FOR UPDATE"
                        ),
                        {"pid": pid},
                    )
                    .mappings()
                    .first()
                )
                if not prod:
                    raise NotFoundError(f"Product {pid} not found")

                branch_inv = (
                    conn.execute(
                        text(
                            "SELECT id, stock_qty FROM branch_inventory "
                            "WHERE branch_id = :bid AND product_id = :pid FOR UPDATE"
                        ),
                        {"bid": resolved_branch, "pid": pid},
                    )
                    .mappings()
                    .first()
                )
                if branch_inv is not None and int(branch_inv["stock_qty"]) < needed_qty:
                    raise ValidationError(f"Insufficient branch stock for {prod['name']}")
                if int(prod["stock_qty"]) < needed_qty:
                    raise ValidationError(f"Insufficient stock for {prod['name']}")

                prod_by_id[pid] = prod
                has_branch_inv[pid] = branch_inv is not None

            total_cents = 0
            resolved: list[dict[str, Any]] = []
            for pid, qty in parsed_items:
                prod = prod_by_id[pid]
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
            for pid in sorted(qty_by_product.keys()):
                total_qty = qty_by_product[pid]
                conn.execute(
                    text("UPDATE products SET stock_qty = stock_qty - :qty WHERE id = :pid"),
                    {"qty": total_qty, "pid": pid},
                )
                if has_branch_inv[pid]:
                    conn.execute(
                        text(
                            "UPDATE branch_inventory "
                            "SET stock_qty = stock_qty - :qty_dec, updated_at = NOW() "
                            "WHERE branch_id = :bid AND product_id = :pid"
                        ),
                        {
                            "qty_dec": total_qty,
                            "bid": resolved_branch,
                            "pid": pid,
                        },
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
            "o.refunded_cents, o.currency, o.notes, o.created_at "
            "FROM orders o JOIN branches b ON b.id = o.branch_id "
        )
        params: dict[str, Any] = {}
        if branch_id:
            query += "WHERE o.branch_id = :bid "
            params["bid"] = _parse_uuid(branch_id, "branch_id")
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

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        from_clause = "FROM orders o JOIN branches b ON b.id = o.branch_id "
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if branch_id:
            where_clauses.append("o.branch_id = :bid")
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(o.order_number ILIKE :q_num OR o.customer_name ILIKE :q_name "
                "OR o.customer_email ILIKE :q_email)"
            )
            params["q_num"] = pattern
            params["q_name"] = pattern
            params["q_email"] = pattern
        clean_status = status.strip() if status else ""
        if clean_status:
            where_clauses.append("o.status = :st")
            params["st"] = clean_status

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(text(f"SELECT COUNT(*) {from_clause}{where_sql}"), params).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, "
                        "o.customer_email, o.customer_name, o.status, o.payment_status, "
                        "o.total_cents, o.commission_cents, o.refunded_cents, o.currency, "
                        f"o.notes, o.created_at {from_clause}{where_sql} "
                        "ORDER BY o.created_at DESC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            items = [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]
            return items, total_count

    def get_order_branch_id(self, ctx: CompanyContext, order_id: UUID) -> str:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text("SELECT branch_id FROM orders WHERE id = :oid"),
                    {"oid": order_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Order not found")
            return str(row["branch_id"])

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

    def list_order_refunds(self, ctx: CompanyContext, order_id: UUID) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, order_id, branch_id, amount_cents, commission_reversal_cents, "
                        "reason, restock_items, refunded_by_email, created_at "
                        "FROM order_refunds "
                        "WHERE order_id = :oid "
                        "ORDER BY created_at DESC"
                    ),
                    {"oid": order_id},
                )
                .mappings()
                .all()
            )
            return [
                {
                    "id": str(r["id"]),
                    "order_id": str(r["order_id"]),
                    "branch_id": str(r["branch_id"]),
                    "amount_cents": int(r["amount_cents"]),
                    "commission_reversal_cents": int(r["commission_reversal_cents"]),
                    "reason": str(r["reason"]),
                    "restock_items": bool(r["restock_items"]),
                    "refunded_by_email": str(r["refunded_by_email"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]

    def refund_order(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        amount_cents: int,
        reason: str,
        restock_items: bool,
        refunded_by_email: str,
        mail: MailPort | None = None,
        actor_role: str = "",
    ) -> dict[str, Any]:
        if amount_cents <= 0:
            raise ValidationError("Refund amount must be greater than zero")
        clean_reason = reason.strip()
        if len(clean_reason) < 3:
            raise ValidationError("Refund reason must be at least 3 characters")

        today_date = datetime.now(UTC).date()
        period_month = today_date.strftime("%Y-%m")
        refund_id = uuid4()

        with company_session(ctx) as conn:
            order = (
                conn.execute(
                    text(
                        "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, "
                        "o.customer_email, o.status, o.payment_status, o.total_cents, "
                        "o.refunded_cents, o.currency "
                        "FROM orders o JOIN branches b ON b.id = o.branch_id "
                        "WHERE o.id = :oid FOR UPDATE OF o"
                    ),
                    {"oid": order_id},
                )
                .mappings()
                .first()
            )
            if not order:
                raise NotFoundError("Order not found")

            if order["status"] == OrderStatus.CANCELLED.value:
                raise ValidationError("Cancelled orders cannot be refunded")

            if order["payment_status"] not in (
                PaymentStatus.PAID.value,
                PaymentStatus.PARTIALLY_REFUNDED.value,
            ):
                raise ValidationError("Only paid or partially refunded orders can be refunded")

            total_cents = int(order["total_cents"])
            already_refunded = int(order["refunded_cents"])
            remaining = total_cents - already_refunded
            if amount_cents > remaining:
                raise ValidationError(
                    f"Refund amount ({amount_cents}) exceeds remaining refundable balance "
                    f"({remaining})"
                )

            comm_reversal = calculate_commission_cents(amount_cents)
            new_refunded = already_refunded + amount_cents
            is_full = new_refunded == total_cents
            actual_restock = bool(restock_items and is_full)
            new_pst = (
                PaymentStatus.REFUNDED.value if is_full else PaymentStatus.PARTIALLY_REFUNDED.value
            )
            new_ost = OrderStatus.REFUNDED.value if is_full else str(order["status"])

            refund_row = (
                conn.execute(
                    text(
                        "INSERT INTO order_refunds "
                        "(id, company_id, order_id, branch_id, amount_cents, "
                        "commission_reversal_cents, reason, restock_items, refunded_by_email) "
                        "VALUES (:id, :cid, :oid, :bid, :amt, "
                        ":comm_rev, :reason, :restock, :email) "
                        "RETURNING id, order_id, branch_id, amount_cents, "
                        "commission_reversal_cents, reason, restock_items, refunded_by_email, "
                        "created_at"
                    ),
                    {
                        "id": refund_id,
                        "cid": ctx.company_id,
                        "oid": order_id,
                        "bid": order["branch_id"],
                        "amt": amount_cents,
                        "comm_rev": comm_reversal,
                        "reason": clean_reason,
                        "restock": actual_restock,
                        "email": refunded_by_email,
                    },
                )
                .mappings()
                .one()
            )

            conn.execute(
                text(
                    "UPDATE orders SET refunded_cents = :rc, payment_status = :pst, "
                    "status = :ost, updated_at = NOW() WHERE id = :oid"
                ),
                {"rc": new_refunded, "pst": new_pst, "ost": new_ost, "oid": order_id},
            )

            if actual_restock:
                order_items = (
                    conn.execute(
                        text(
                            "SELECT product_id, quantity FROM order_items "
                            "WHERE order_id = :oid AND product_id IS NOT NULL"
                        ),
                        {"oid": order_id},
                    )
                    .mappings()
                    .all()
                )
                for item in order_items:
                    restock_qty = int(item["quantity"])
                    conn.execute(
                        text("UPDATE products SET stock_qty = stock_qty + :qty WHERE id = :pid"),
                        {"qty": restock_qty, "pid": item["product_id"]},
                    )
                    conn.execute(
                        text(
                            "INSERT INTO branch_inventory "
                            "(id, company_id, branch_id, product_id, stock_qty, updated_at) "
                            "VALUES (:id, :cid, :bid, :pid, :qty, NOW()) "
                            "ON CONFLICT (branch_id, product_id) "
                            "DO UPDATE SET "
                            "stock_qty = branch_inventory.stock_qty + EXCLUDED.stock_qty, "
                            "updated_at = NOW()"
                        ),
                        {
                            "id": uuid4(),
                            "cid": ctx.company_id,
                            "bid": order["branch_id"],
                            "pid": item["product_id"],
                            "qty": restock_qty,
                        },
                    )

            order_branch_uuid = UUID(str(order["branch_id"]))
            branch_name = str(order["branch_name"])
            order_number = str(order["order_number"])
            customer_email = str(order["customer_email"])
            currency = str(order["currency"])

            journal_lines: list[tuple[str, int, int, str]] = [
                ("4900", amount_cents, 0, f"Customer refund {order_number}"),
                ("1120", 0, amount_cents, f"Cash refund payout {order_number}"),
            ]
            if comm_reversal > 0:
                journal_lines.append(
                    ("2150", comm_reversal, 0, "Reversal of 1% commission payable")
                )
                journal_lines.append(
                    ("5200", 0, comm_reversal, "Reversal of 1% commission expense")
                )

            journal_res = SqlAlchemyAccountingRepository().post_balanced_journal(
                ctx=ctx,
                branch_id=order_branch_uuid,
                reference_type="commerce_order_refund",
                reference_id=refund_id,
                description=f"Order {order_number} refund ({new_pst}): {clean_reason}",
                lines=journal_lines,
                entry_date=today_date,
                conn=conn,
            )

            email_subject = f"[{ctx.name}] Refund Processed for Order {order_number}"
            email_body = (
                f"A refund of ${amount_cents / 100:.2f} {currency} has been processed for "
                f"order {order_number} ({branch_name}).\n"
                f"Payment status: {new_pst}\n"
                f"Total refunded: ${new_refunded / 100:.2f} / "
                f"${total_cents / 100:.2f} {currency}\n"
                f"Reason: {clean_reason}\n"
            )

            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
                actor_email=refunded_by_email,
                actor_role=actor_role,
                action="order.refund",
                resource_type="order",
                resource_id=str(order_id),
                metadata={
                    "refund_id": str(refund_id),
                    "order_number": order_number,
                    "amount_cents": amount_cents,
                    "commission_reversal_cents": comm_reversal,
                    "restock_items": actual_restock,
                    "payment_status": new_pst,
                    "reason": clean_reason,
                },
                branch_id=order_branch_uuid,
                conn=conn,
            )
            SqlAlchemyOutboxRepository().enqueue_event(
                ctx=ctx,
                aggregate_type="order",
                aggregate_id=str(order_id),
                event_type="email.order_refund",
                payload={
                    "to_email": customer_email,
                    "subject": email_subject,
                    "body_text": email_body,
                    "order_id": str(order_id),
                    "order_number": order_number,
                    "refund_id": str(refund_id),
                },
                conn=conn,
            )

            refund_dict = {
                "id": str(refund_row["id"]),
                "order_id": str(refund_row["order_id"]),
                "branch_id": str(refund_row["branch_id"]),
                "amount_cents": int(refund_row["amount_cents"]),
                "commission_reversal_cents": int(refund_row["commission_reversal_cents"]),
                "reason": str(refund_row["reason"]),
                "restock_items": bool(refund_row["restock_items"]),
                "refunded_by_email": str(refund_row["refunded_by_email"]),
                "created_at": refund_row["created_at"].isoformat(),
            }

        SqlAlchemyBillingRepository().record_commission_accrual(
            company_id=ctx.company_id,
            branch_id=order_branch_uuid,
            branch_name=branch_name,
            order_id=order_id,
            order_number=order_number,
            entry_type="refund_reversal",
            gross_amount_cents=amount_cents,
            billing_month=period_month,
        )

        mail_adapter = mail or SmtpMailAdapter()
        try:
            mail_adapter.send_email(
                to_email=customer_email,
                subject=email_subject,
                body_text=email_body,
            )
        except Exception:
            logger.warning(
                "Failed to send refund notification email for order %s",
                order_number,
                exc_info=True,
            )

        return {
            "refund": refund_dict,
            "order": {
                "id": str(order_id),
                "order_number": order_number,
                "status": new_ost,
                "payment_status": new_pst,
                "total_cents": total_cents,
                "refunded_cents": new_refunded,
            },
            "commission_reversal_cents": comm_reversal,
            "journal": journal_res,
        }


@router.get("/api/public/products/{sku}")
def get_public_product_detail(
    sku: str,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    from app.organization.workspace.presentation.router import SqlAlchemyWorkspaceRepository

    try:
        product, branch_stock = SqlAlchemyCommerceRepository().get_public_product_by_sku(ctx, sku)
        ui_config = SqlAlchemyWorkspaceRepository().get_ui_config(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)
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
        "ui_config": ui_config,
        "product": product,
        "branch_stock": branch_stock,
    }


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


@router.patch("/api/admin/categories/{category_id}")
def update_category(
    category_id: UUID,
    body: CategoryUpdateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyCommerceRepository().update_category(
            ctx, category_id, body.model_dump(exclude_unset=True)
        )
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
    response: Response,
    branch_id: str | None = None,
    q: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total_count = SqlAlchemyCommerceRepository().list_products_paginated(
            ctx,
            branch_id=effective_branch,
            q=q,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.post("/api/admin/products", status_code=201)
def create_product(
    body: ProductCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> dict[str, Any]:
    data = body.model_dump()
    data["branch_id"] = enforce_branch_scope(principal, ctx.slug, body.branch_id)
    try:
        return SqlAlchemyCommerceRepository().create_product(ctx, data)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/admin/products/{product_id}")
def update_product(
    product_id: UUID,
    body: ProductUpdateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> dict[str, Any]:
    repo = SqlAlchemyCommerceRepository()
    try:
        existing_branch_id = repo.get_product_branch_id(ctx, product_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    _assert_product_branch_mutable(principal, ctx.slug, existing_branch_id)
    data = body.model_dump(exclude_unset=True)
    if "branch_id" in data:
        _assert_product_branch_mutable(principal, ctx.slug, data["branch_id"])
    try:
        return repo.update_product(ctx, product_id, data)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/products/{product_id}", status_code=204)
def delete_product(
    product_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> Response:
    repo = SqlAlchemyCommerceRepository()
    try:
        existing_branch_id = repo.get_product_branch_id(ctx, product_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    _assert_product_branch_mutable(principal, ctx.slug, existing_branch_id)
    try:
        repo.delete_product(ctx, product_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)


@router.get("/api/admin/orders")
def list_orders(
    response: Response,
    branch_id: str | None = None,
    q: str | None = None,
    status: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total_count = SqlAlchemyCommerceRepository().list_orders_paginated(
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


@router.patch("/api/admin/orders/{order_id}/status")
def update_order_status(
    order_id: UUID,
    body: OrderStatusUpdateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_MANAGE)),
) -> dict[str, Any]:
    repo = SqlAlchemyCommerceRepository()
    try:
        existing_branch_id = repo.get_order_branch_id(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, existing_branch_id)
    try:
        return repo.update_order_status(ctx, order_id, body.status, body.notes)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/orders/{order_id}/refund", status_code=201)
def refund_order(
    order_id: UUID,
    body: OrderRefundRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_MANAGE)),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    repo = SqlAlchemyCommerceRepository()
    try:
        order_branch_id = repo.get_order_branch_id(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, order_branch_id)
    role = principal.role_for_company(ctx.slug)
    try:
        return repo.refund_order(
            ctx=ctx,
            order_id=order_id,
            amount_cents=body.amount_cents,
            reason=body.reason,
            restock_items=body.restock_items,
            refunded_by_email=principal.email,
            mail=mail,
            actor_role=role.value if role else "",
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/orders/{order_id}/refunds")
def list_order_refunds(
    order_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_READ)),
) -> list[dict[str, Any]]:
    repo = SqlAlchemyCommerceRepository()
    try:
        order_branch_id = repo.get_order_branch_id(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, order_branch_id)
    try:
        return repo.list_order_refunds(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
