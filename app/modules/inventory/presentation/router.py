from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.organization.audit.infrastructure.repository import SqlAlchemyAuditRepository
from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import DomainError, NotFoundError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/inventory", tags=["inventory"])

_SYNC_PRODUCT_STOCK_SQL = (
    "UPDATE products "
    "SET stock_qty = COALESCE("
    "(SELECT SUM(stock_qty) FROM branch_inventory WHERE product_id = :pid_sum), 0"
    ") WHERE id = :pid_upd"
)


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


class InventoryUpsertRequest(BaseModel):
    branch_id: str
    product_id: str
    stock_qty: int = Field(..., ge=0)


class StockTransferRequest(BaseModel):
    product_id: str
    from_branch_id: str
    to_branch_id: str
    quantity: int = Field(..., gt=0)
    notes: str = Field(default="", max_length=240)


class SqlAlchemyInventoryRepository:
    def list_inventory(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT bi.id, bi.branch_id, b.name AS branch_name, b.code AS branch_code, "
            "bi.product_id, p.sku, p.name AS product_name, bi.stock_qty, bi.updated_at "
            "FROM branch_inventory bi "
            "JOIN branches b ON b.id = bi.branch_id "
            "JOIN products p ON p.id = bi.product_id "
            "WHERE 1=1 "
        )
        params: dict[str, Any] = {}
        if branch_id:
            query += "AND bi.branch_id = :bid "
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        if product_id:
            query += "AND bi.product_id = :pid "
            params["pid"] = _parse_uuid(product_id, "product_id")
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            query += "AND (p.sku ILIKE :q_sku OR p.name ILIKE :q_name OR b.name ILIKE :q_branch) "
            params["q_sku"] = pattern
            params["q_name"] = pattern
            params["q_branch"] = pattern
        query += "ORDER BY p.sku ASC, b.is_headquarters DESC, b.name ASC"

        with company_session(ctx) as conn:
            rows = conn.execute(text(query), params).mappings().all()
            return [
                {
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]),
                    "branch_name": str(r["branch_name"]),
                    "branch_code": str(r["branch_code"]),
                    "product_id": str(r["product_id"]),
                    "sku": str(r["sku"]),
                    "product_name": str(r["product_name"]),
                    "stock_qty": int(r["stock_qty"]),
                    "updated_at": r["updated_at"].isoformat(),
                }
                for r in rows
            ]

    def upsert_stock(
        self,
        ctx: CompanyContext,
        branch_id: str,
        product_id: str,
        stock_qty: int,
    ) -> dict[str, Any]:
        branch_uuid = _parse_uuid(branch_id, "branch_id")
        product_uuid = _parse_uuid(product_id, "product_id")
        if stock_qty < 0:
            raise ValidationError("stock_qty must be >= 0")

        with company_session(ctx) as conn:
            branch = (
                conn.execute(
                    text("SELECT id, name, code, is_active FROM branches WHERE id = :bid"),
                    {"bid": branch_uuid},
                )
                .mappings()
                .first()
            )
            if not branch:
                raise NotFoundError(f"Branch '{branch_id}' not found")
            if not bool(branch["is_active"]):
                raise ValidationError(f"Branch '{branch_id}' is inactive")

            product = (
                conn.execute(
                    text("SELECT id, sku, name FROM products WHERE id = :pid"),
                    {"pid": product_uuid},
                )
                .mappings()
                .first()
            )
            if not product:
                raise NotFoundError(f"Product '{product_id}' not found")

            upserted = (
                conn.execute(
                    text(
                        "INSERT INTO branch_inventory "
                        "(id, company_id, branch_id, product_id, stock_qty, updated_at) "
                        "VALUES (:id, :cid, :bid, :pid, :qty, NOW()) "
                        "ON CONFLICT (branch_id, product_id) "
                        "DO UPDATE SET stock_qty = EXCLUDED.stock_qty, updated_at = NOW() "
                        "RETURNING id, branch_id, product_id, stock_qty, updated_at"
                    ),
                    {
                        "id": uuid4(),
                        "cid": ctx.company_id,
                        "bid": branch_uuid,
                        "pid": product_uuid,
                        "qty": int(stock_qty),
                    },
                )
                .mappings()
                .one()
            )

            conn.execute(
                text(_SYNC_PRODUCT_STOCK_SQL),
                {"pid_sum": product_uuid, "pid_upd": product_uuid},
            )

            return {
                "id": str(upserted["id"]),
                "branch_id": str(upserted["branch_id"]),
                "branch_name": str(branch["name"]),
                "branch_code": str(branch["code"]),
                "product_id": str(upserted["product_id"]),
                "sku": str(product["sku"]),
                "product_name": str(product["name"]),
                "stock_qty": int(upserted["stock_qty"]),
                "updated_at": upserted["updated_at"].isoformat(),
            }

    def list_transfers(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT st.id, st.product_id, p.sku, p.name AS product_name, "
            "st.from_branch_id, fb.name AS from_branch_name, "
            "st.to_branch_id, tb.name AS to_branch_name, "
            "st.quantity, st.notes, st.transferred_by_email, st.created_at "
            "FROM stock_transfers st "
            "JOIN products p ON p.id = st.product_id "
            "JOIN branches fb ON fb.id = st.from_branch_id "
            "JOIN branches tb ON tb.id = st.to_branch_id "
        )
        params: dict[str, Any] = {}
        if branch_id:
            bid = _parse_uuid(branch_id, "branch_id")
            query += "WHERE (st.from_branch_id = :fbid OR st.to_branch_id = :tbid) "
            params["fbid"] = bid
            params["tbid"] = bid
        query += "ORDER BY st.created_at DESC"

        with company_session(ctx) as conn:
            rows = conn.execute(text(query), params).mappings().all()
            return [
                {
                    "id": str(r["id"]),
                    "product_id": str(r["product_id"]),
                    "sku": str(r["sku"]),
                    "product_name": str(r["product_name"]),
                    "from_branch_id": str(r["from_branch_id"]),
                    "from_branch_name": str(r["from_branch_name"]),
                    "to_branch_id": str(r["to_branch_id"]),
                    "to_branch_name": str(r["to_branch_name"]),
                    "quantity": int(r["quantity"]),
                    "notes": str(r["notes"]),
                    "transferred_by_email": str(r["transferred_by_email"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]

    def transfer_stock(
        self,
        ctx: CompanyContext,
        product_id: str,
        from_branch_id: str,
        to_branch_id: str,
        quantity: int,
        notes: str,
        transferred_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]:
        product_uuid = _parse_uuid(product_id, "product_id")
        from_uuid = _parse_uuid(from_branch_id, "from_branch_id")
        to_uuid = _parse_uuid(to_branch_id, "to_branch_id")

        if quantity <= 0:
            raise ValidationError("Transfer quantity must be greater than zero")
        if from_uuid == to_uuid:
            raise ValidationError("Source and destination branches must differ")

        clean_notes = notes.strip()
        transfer_id = uuid4()

        with company_session(ctx) as conn:
            from_branch = (
                conn.execute(
                    text("SELECT id, name, is_active FROM branches WHERE id = :bid"),
                    {"bid": from_uuid},
                )
                .mappings()
                .first()
            )
            if not from_branch:
                raise NotFoundError(f"Source branch '{from_branch_id}' not found")
            if not bool(from_branch["is_active"]):
                raise ValidationError("Source branch is inactive")

            to_branch = (
                conn.execute(
                    text("SELECT id, name, is_active FROM branches WHERE id = :bid"),
                    {"bid": to_uuid},
                )
                .mappings()
                .first()
            )
            if not to_branch:
                raise NotFoundError(f"Destination branch '{to_branch_id}' not found")
            if not bool(to_branch["is_active"]):
                raise ValidationError("Destination branch is inactive")

            product = (
                conn.execute(
                    text("SELECT id, sku, name FROM products WHERE id = :pid"),
                    {"pid": product_uuid},
                )
                .mappings()
                .first()
            )
            if not product:
                raise NotFoundError(f"Product '{product_id}' not found")

            # Ensure both branch_inventory rows exist in deterministic order BEFORE locking
            b1, b2 = sorted((from_uuid, to_uuid))
            for ensure_bid in (b1, b2):
                conn.execute(
                    text(
                        "INSERT INTO branch_inventory "
                        "(id, company_id, branch_id, product_id, stock_qty) "
                        "VALUES (:id, :cid, :bid, :pid, 0) "
                        "ON CONFLICT (branch_id, product_id) DO NOTHING"
                    ),
                    {
                        "id": uuid4(),
                        "cid": ctx.company_id,
                        "bid": ensure_bid,
                        "pid": product_uuid,
                    },
                )

            # Lock both rows in deterministic ascending UUID order to prevent deadlocks
            locked = (
                conn.execute(
                    text(
                        "SELECT id, branch_id, stock_qty "
                        "FROM branch_inventory "
                        "WHERE product_id = :pid AND branch_id IN (:b1, :b2) "
                        "ORDER BY branch_id ASC FOR UPDATE"
                    ),
                    {"pid": product_uuid, "b1": b1, "b2": b2},
                )
                .mappings()
                .all()
            )
            stock_by_branch = {UUID(str(r["branch_id"])): int(r["stock_qty"]) for r in locked}
            if stock_by_branch.get(from_uuid, 0) < quantity:
                raise ValidationError("Insufficient stock in source branch")

            conn.execute(
                text(
                    "UPDATE branch_inventory "
                    "SET stock_qty = stock_qty - :qty, updated_at = NOW() "
                    "WHERE branch_id = :bid AND product_id = :pid"
                ),
                {"qty": int(quantity), "bid": from_uuid, "pid": product_uuid},
            )
            conn.execute(
                text(
                    "UPDATE branch_inventory "
                    "SET stock_qty = stock_qty + :qty, updated_at = NOW() "
                    "WHERE branch_id = :bid AND product_id = :pid"
                ),
                {"qty": int(quantity), "bid": to_uuid, "pid": product_uuid},
            )

            tr_row = (
                conn.execute(
                    text(
                        "INSERT INTO stock_transfers "
                        "(id, company_id, product_id, from_branch_id, to_branch_id, "
                        "quantity, notes, transferred_by_email) "
                        "VALUES (:id, :cid, :pid, :fbid, :tbid, :qty, :notes, :email) "
                        "RETURNING id, created_at"
                    ),
                    {
                        "id": transfer_id,
                        "cid": ctx.company_id,
                        "pid": product_uuid,
                        "fbid": from_uuid,
                        "tbid": to_uuid,
                        "qty": int(quantity),
                        "notes": clean_notes,
                        "email": transferred_by_email,
                    },
                )
                .mappings()
                .one()
            )

            conn.execute(
                text(_SYNC_PRODUCT_STOCK_SQL),
                {"pid_sum": product_uuid, "pid_upd": product_uuid},
            )

            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
                actor_email=transferred_by_email,
                actor_role=actor_role,
                action="inventory.stock_transfer",
                resource_type="stock_transfer",
                resource_id=str(transfer_id),
                metadata={
                    "product_id": str(product_uuid),
                    "sku": str(product["sku"]),
                    "from_branch_id": str(from_uuid),
                    "to_branch_id": str(to_uuid),
                    "quantity": int(quantity),
                    "notes": clean_notes,
                },
                branch_id=from_uuid,
                conn=conn,
            )

            return {
                "id": str(tr_row["id"]),
                "product_id": str(product_uuid),
                "sku": str(product["sku"]),
                "product_name": str(product["name"]),
                "from_branch_id": str(from_uuid),
                "from_branch_name": str(from_branch["name"]),
                "to_branch_id": str(to_uuid),
                "to_branch_name": str(to_branch["name"]),
                "quantity": int(quantity),
                "notes": clean_notes,
                "transferred_by_email": transferred_by_email,
                "created_at": tr_row["created_at"].isoformat(),
            }


@router.get("")
def list_inventory(
    branch_id: str | None = None,
    product_id: str | None = None,
    q: str | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        return SqlAlchemyInventoryRepository().list_inventory(
            ctx,
            branch_id=effective_branch,
            product_id=product_id,
            q=q,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.put("")
def upsert_inventory(
    body: InventoryUpsertRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, body.branch_id)
    try:
        return SqlAlchemyInventoryRepository().upsert_stock(
            ctx,
            branch_id=body.branch_id,
            product_id=body.product_id,
            stock_qty=body.stock_qty,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/transfers")
def list_transfers(
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        return SqlAlchemyInventoryRepository().list_transfers(ctx, branch_id=effective_branch)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/transfers", status_code=201)
def create_transfer(
    body: StockTransferRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, body.from_branch_id)
    role = principal.role_for_company(ctx.slug)
    try:
        return SqlAlchemyInventoryRepository().transfer_stock(
            ctx,
            product_id=body.product_id,
            from_branch_id=body.from_branch_id,
            to_branch_id=body.to_branch_id,
            quantity=body.quantity,
            notes=body.notes,
            transferred_by_email=principal.email,
            actor_role=role.value if role else "",
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
