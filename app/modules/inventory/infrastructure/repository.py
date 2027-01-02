from __future__ import annotations

from collections.abc import Iterable
from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.sql.elements import ColumnElement

from app.modules.commerce import public as commerce_public
from app.modules.inventory.infrastructure.models import (
    BranchInventoryModel,
    StockTransferModel,
)
from app.organization.audit import public as audit_public
from app.organization.branches import public as branches_public
from app.shared_kernel.domain.exceptions import NotFoundError, ValidationError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


class SqlAlchemyInventoryRepository:
    @staticmethod
    def _sum_product_stock(conn: Connection, product_id: UUID) -> int:
        return int(
            orm_session(conn).scalar(
                select(func.coalesce(func.sum(BranchInventoryModel.stock_qty), 0)).where(
                    BranchInventoryModel.product_id == product_id
                )
            )
            or 0
        )

    @staticmethod
    def _sum_products_stock(conn: Connection, product_ids: Iterable[UUID]) -> dict[UUID, int]:
        unique_ids = list(dict.fromkeys(product_ids))
        if not unique_ids:
            return {}
        rows = (
            orm_session(conn)
            .execute(
                select(
                    BranchInventoryModel.product_id,
                    func.coalesce(func.sum(BranchInventoryModel.stock_qty), 0),
                )
                .where(BranchInventoryModel.product_id.in_(unique_ids))
                .group_by(BranchInventoryModel.product_id)
            )
            .all()
        )
        totals: dict[UUID, int] = {pid: 0 for pid in unique_ids}
        for pid, total in rows:
            totals[pid] = int(total)
        return totals

    @staticmethod
    def _build_inventory_conditions(
        ctx: CompanyContext,
        conn: Connection,
        *,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
    ) -> list[ColumnElement[bool]] | None:
        conditions: list[ColumnElement[bool]] = []
        if branch_id:
            conditions.append(BranchInventoryModel.branch_id == _parse_uuid(branch_id, "branch_id"))
        if product_id:
            conditions.append(
                BranchInventoryModel.product_id == _parse_uuid(product_id, "product_id")
            )
        clean_q = q.strip() if q else ""
        if clean_q:
            matching_pids = commerce_public.search_product_ids(ctx, q=clean_q, conn=conn)
            matching_bids = branches_public.search_branch_ids(ctx, q=clean_q, conn=conn)
            q_clauses: list[ColumnElement[bool]] = []
            if matching_pids:
                q_clauses.append(BranchInventoryModel.product_id.in_(matching_pids))
            if matching_bids:
                q_clauses.append(BranchInventoryModel.branch_id.in_(matching_bids))
            if not q_clauses:
                return None
            conditions.append(or_(*q_clauses))
        return conditions

    @staticmethod
    def _enrich_inventory_rows(
        ctx: CompanyContext,
        conn: Connection,
        models: list[BranchInventoryModel],
        *,
        sort_by_sku_and_branch: bool = False,
    ) -> list[dict[str, Any]]:
        if not models:
            return []
        branch_ids = [m.branch_id for m in models]
        product_ids = [m.product_id for m in models]
        branches_by_id = branches_public.get_branches_by_ids(ctx, branch_ids, conn=conn)
        products_by_id = commerce_public.get_products_by_ids(ctx, product_ids, conn=conn)

        enriched: list[tuple[tuple[str, int, str, str], dict[str, Any]]] = []
        for m in models:
            branch = branches_by_id.get(m.branch_id)
            product = products_by_id.get(m.product_id)
            if branch is None or product is None:
                continue
            sku = str(product["sku"])
            product_name = str(product["name"])
            branch_name = str(branch["name"])
            is_hq_rank = 0 if bool(branch.get("is_headquarters")) else 1
            item = {
                "id": str(m.id),
                "branch_id": str(m.branch_id),
                "branch_name": branch_name,
                "branch_code": str(branch["code"]),
                "product_id": str(m.product_id),
                "sku": sku,
                "product_name": product_name,
                "stock_qty": int(m.stock_qty),
                "updated_at": m.updated_at.isoformat(),
            }
            enriched.append(((sku, is_hq_rank, branch_name, str(m.id)), item))

        if sort_by_sku_and_branch:
            enriched.sort(key=lambda pair: pair[0])
        return [item for _key, item in enriched]

    def list_inventory(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        with company_read_only_session(ctx) as conn:
            conditions = self._build_inventory_conditions(
                ctx,
                conn,
                branch_id=branch_id,
                product_id=product_id,
                q=q,
            )
            if conditions is None:
                return []
            models = list(
                orm_session(conn).scalars(select(BranchInventoryModel).where(*conditions)).all()
            )
            return self._enrich_inventory_rows(ctx, conn, models, sort_by_sku_and_branch=True)

    def list_inventory_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            conditions = self._build_inventory_conditions(
                ctx,
                conn,
                branch_id=branch_id,
                product_id=product_id,
                q=q,
            )
            if conditions is None:
                return [], 0
            db = orm_session(conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(BranchInventoryModel).where(*conditions))
                or 0
            )
            if total_count == 0:
                return [], 0
            models = list(
                db.scalars(
                    select(BranchInventoryModel)
                    .where(*conditions)
                    .order_by(
                        BranchInventoryModel.updated_at.desc(),
                        BranchInventoryModel.id.asc(),
                    )
                    .limit(page_size)
                    .offset(offset)
                ).all()
            )
            return self._enrich_inventory_rows(ctx, conn, models), total_count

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
            branch = branches_public.get_branch_by_id(ctx, branch_uuid, conn=conn)
            if not branch:
                raise NotFoundError(f"Branch '{branch_id}' not found")
            if not bool(branch["is_active"]):
                raise ValidationError(f"Branch '{branch_id}' is inactive")

            product = commerce_public.get_product_by_id(ctx, product_uuid, conn=conn)
            if not product:
                raise NotFoundError(f"Product '{product_id}' not found")

            db = orm_session(conn)
            upserted = db.scalar(
                pg_insert(BranchInventoryModel)
                .values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    branch_id=branch_uuid,
                    product_id=product_uuid,
                    stock_qty=int(stock_qty),
                )
                .on_conflict_do_update(
                    index_elements=[
                        BranchInventoryModel.branch_id,
                        BranchInventoryModel.product_id,
                    ],
                    set_={
                        "stock_qty": int(stock_qty),
                        "updated_at": func.now(),
                    },
                )
                .returning(BranchInventoryModel),
                execution_options={"populate_existing": True},
            )
            assert upserted is not None

            total_stock = self._sum_product_stock(conn, product_uuid)
            commerce_public.sync_product_total_stock(
                ctx,
                product_id=product_uuid,
                total_stock_qty=total_stock,
                conn=conn,
            )

            return {
                "id": str(upserted.id),
                "branch_id": str(upserted.branch_id),
                "branch_name": str(branch["name"]),
                "branch_code": str(branch["code"]),
                "product_id": str(upserted.product_id),
                "sku": str(product["sku"]),
                "product_name": str(product["name"]),
                "stock_qty": int(upserted.stock_qty),
                "updated_at": upserted.updated_at.isoformat(),
            }

    @staticmethod
    def _enrich_transfers(
        ctx: CompanyContext,
        conn: Connection,
        models: list[StockTransferModel],
    ) -> list[dict[str, Any]]:
        if not models:
            return []
        product_ids = [m.product_id for m in models]
        branch_ids: list[UUID] = []
        for m in models:
            branch_ids.append(m.from_branch_id)
            branch_ids.append(m.to_branch_id)
        products_by_id = commerce_public.get_products_by_ids(ctx, product_ids, conn=conn)
        branches_by_id = branches_public.get_branches_by_ids(ctx, branch_ids, conn=conn)

        items: list[dict[str, Any]] = []
        for m in models:
            product = products_by_id.get(m.product_id)
            from_branch = branches_by_id.get(m.from_branch_id)
            to_branch = branches_by_id.get(m.to_branch_id)
            if product is None or from_branch is None or to_branch is None:
                continue
            items.append(
                {
                    "id": str(m.id),
                    "product_id": str(m.product_id),
                    "sku": str(product["sku"]),
                    "product_name": str(product["name"]),
                    "from_branch_id": str(m.from_branch_id),
                    "from_branch_name": str(from_branch["name"]),
                    "to_branch_id": str(m.to_branch_id),
                    "to_branch_name": str(to_branch["name"]),
                    "quantity": int(m.quantity),
                    "notes": str(m.notes),
                    "transferred_by_email": str(m.transferred_by_email),
                    "created_at": m.created_at.isoformat(),
                }
            )
        return items

    def list_transfers(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        stmt = select(StockTransferModel)
        if branch_id:
            bid = _parse_uuid(branch_id, "branch_id")
            stmt = stmt.where(
                or_(
                    StockTransferModel.from_branch_id == bid,
                    StockTransferModel.to_branch_id == bid,
                )
            )
        stmt = stmt.order_by(StockTransferModel.created_at.desc())

        with company_read_only_session(ctx) as conn:
            models = list(orm_session(conn).scalars(stmt).all())
            return self._enrich_transfers(ctx, conn, models)

    def list_transfers_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        stmt = select(StockTransferModel)
        count_stmt = select(func.count()).select_from(StockTransferModel)
        if branch_id:
            bid = _parse_uuid(branch_id, "branch_id")
            cond = or_(
                StockTransferModel.from_branch_id == bid,
                StockTransferModel.to_branch_id == bid,
            )
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(db.scalar(count_stmt) or 0)
            models = list(
                db.scalars(
                    stmt.order_by(
                        StockTransferModel.created_at.desc(),
                        StockTransferModel.id.asc(),
                    )
                    .limit(page_size)
                    .offset(offset)
                ).all()
            )
            return self._enrich_transfers(ctx, conn, models), total_count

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
            branches_by_id = branches_public.get_branches_by_ids(
                ctx, [from_uuid, to_uuid], conn=conn
            )
            from_branch = branches_by_id.get(from_uuid)
            if not from_branch:
                raise NotFoundError(f"Source branch '{from_branch_id}' not found")
            if not bool(from_branch["is_active"]):
                raise ValidationError("Source branch is inactive")

            to_branch = branches_by_id.get(to_uuid)
            if not to_branch:
                raise NotFoundError(f"Destination branch '{to_branch_id}' not found")
            if not bool(to_branch["is_active"]):
                raise ValidationError("Destination branch is inactive")

            product = commerce_public.get_product_by_id(ctx, product_uuid, conn=conn)
            if not product:
                raise NotFoundError(f"Product '{product_id}' not found")

            db = orm_session(conn)
            # Ensure both branch_inventory rows exist in deterministic order BEFORE locking
            b1, b2 = sorted((from_uuid, to_uuid))
            for ensure_bid in (b1, b2):
                db.execute(
                    pg_insert(BranchInventoryModel)
                    .values(
                        id=uuid4(),
                        company_id=ctx.company_id,
                        branch_id=ensure_bid,
                        product_id=product_uuid,
                        stock_qty=0,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[
                            BranchInventoryModel.branch_id,
                            BranchInventoryModel.product_id,
                        ]
                    )
                )

            # Lock both rows in deterministic ascending UUID order to prevent deadlocks
            locked = db.scalars(
                select(BranchInventoryModel)
                .where(
                    BranchInventoryModel.product_id == product_uuid,
                    BranchInventoryModel.branch_id.in_([b1, b2]),
                )
                .order_by(BranchInventoryModel.branch_id.asc())
                .with_for_update()
            ).all()
            stock_by_branch = {row.branch_id: int(row.stock_qty) for row in locked}
            if stock_by_branch.get(from_uuid, 0) < quantity:
                raise ValidationError("Insufficient stock in source branch")

            db.execute(
                update(BranchInventoryModel)
                .where(
                    BranchInventoryModel.branch_id == from_uuid,
                    BranchInventoryModel.product_id == product_uuid,
                )
                .values(
                    stock_qty=BranchInventoryModel.stock_qty - int(quantity),
                    updated_at=func.now(),
                )
            )
            db.execute(
                update(BranchInventoryModel)
                .where(
                    BranchInventoryModel.branch_id == to_uuid,
                    BranchInventoryModel.product_id == product_uuid,
                )
                .values(
                    stock_qty=BranchInventoryModel.stock_qty + int(quantity),
                    updated_at=func.now(),
                )
            )

            transfer = StockTransferModel(
                id=transfer_id,
                company_id=ctx.company_id,
                product_id=product_uuid,
                from_branch_id=from_uuid,
                to_branch_id=to_uuid,
                quantity=int(quantity),
                notes=clean_notes,
                transferred_by_email=transferred_by_email,
            )
            db.add(transfer)
            db.flush()
            db.refresh(transfer)

            total_stock = self._sum_product_stock(conn, product_uuid)
            commerce_public.sync_product_total_stock(
                ctx,
                product_id=product_uuid,
                total_stock_qty=total_stock,
                conn=conn,
            )

            audit_public.record_audit_event(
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
                "id": str(transfer.id),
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
                "created_at": transfer.created_at.isoformat(),
            }

    # --- Public Gateway Helpers (called via app.modules.inventory.public) ---

    def get_branch_stock_map(
        self,
        ctx: CompanyContext,
        *,
        product_ids: Iterable[UUID],
        branch_id: UUID | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, int]:
        unique_ids = list(dict.fromkeys(product_ids))
        if not unique_ids:
            return {}
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "branch_inventory"):
                return {}
            if branch_id is not None:
                rows = (
                    orm_session(active_conn)
                    .execute(
                        select(
                            BranchInventoryModel.product_id,
                            BranchInventoryModel.stock_qty,
                        ).where(
                            BranchInventoryModel.branch_id == branch_id,
                            BranchInventoryModel.product_id.in_(unique_ids),
                        )
                    )
                    .all()
                )
                return {row[0]: int(row[1]) for row in rows}
            return self._sum_products_stock(active_conn, unique_ids)

    def list_product_branch_stocks(
        self,
        ctx: CompanyContext,
        *,
        product_id: UUID,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "branch_inventory"):
                return []
            models = (
                orm_session(active_conn)
                .scalars(
                    select(BranchInventoryModel).where(
                        BranchInventoryModel.product_id == product_id
                    )
                )
                .all()
            )
            if not models:
                return []
            branch_ids = [m.branch_id for m in models]
            branches_by_id = branches_public.get_branches_by_ids(ctx, branch_ids, conn=active_conn)
            sortable: list[tuple[tuple[int, str], dict[str, Any]]] = []
            for m in models:
                branch = branches_by_id.get(m.branch_id)
                if branch is None or not bool(branch.get("is_active", True)):
                    continue
                is_hq_rank = 0 if bool(branch.get("is_headquarters")) else 1
                branch_name = str(branch["name"])
                sortable.append(
                    (
                        (is_hq_rank, branch_name),
                        {
                            "branch_id": str(m.branch_id),
                            "branch_name": branch_name,
                            "city": str(branch.get("city", "")),
                            "stock_qty": int(m.stock_qty),
                        },
                    )
                )
            sortable.sort(key=lambda pair: pair[0])
            return [item for _key, item in sortable]

    def ensure_initial_stock(
        self,
        ctx: CompanyContext,
        *,
        product_id: UUID,
        branch_id: UUID,
        stock_qty: int,
        conn: TransactionHandle | None = None,
    ) -> None:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "branch_inventory"):
                return
            orm_session(active_conn).execute(
                pg_insert(BranchInventoryModel)
                .values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    branch_id=branch_id,
                    product_id=product_id,
                    stock_qty=int(stock_qty),
                )
                .on_conflict_do_update(
                    index_elements=[
                        BranchInventoryModel.branch_id,
                        BranchInventoryModel.product_id,
                    ],
                    set_={
                        "stock_qty": int(stock_qty),
                        "updated_at": func.now(),
                    },
                )
            )

    def reserve_branch_stock(
        self,
        ctx: CompanyContext,
        *,
        branch_id: UUID,
        items: list[tuple[UUID, int]],
        conn: TransactionHandle,
        product_names: dict[UUID, str] | None = None,
    ) -> dict[UUID, int]:
        active_conn = narrow_connection(conn)
        if active_conn is None:
            raise TypeError("Expected SQLAlchemy Connection, got None")
        if not items or not table_exists(active_conn, ctx.schema_name, "branch_inventory"):
            return {}
        qty_by_product: dict[UUID, int] = {}
        for pid, qty in items:
            qty_by_product[pid] = qty_by_product.get(pid, 0) + int(qty)

        db = orm_session(active_conn)
        updated_pids: list[UUID] = []
        for pid in sorted(qty_by_product.keys()):
            needed_qty = qty_by_product[pid]
            row = db.scalar(
                select(BranchInventoryModel)
                .where(
                    BranchInventoryModel.branch_id == branch_id,
                    BranchInventoryModel.product_id == pid,
                )
                .with_for_update()
            )
            if row is None:
                continue
            if int(row.stock_qty) < needed_qty:
                label = product_names.get(pid, str(pid)) if product_names else str(pid)
                raise ValidationError(f"Insufficient branch stock for {label}")
            db.execute(
                update(BranchInventoryModel)
                .where(BranchInventoryModel.id == row.id)
                .values(
                    stock_qty=BranchInventoryModel.stock_qty - needed_qty,
                    updated_at=func.now(),
                )
            )
            updated_pids.append(pid)

        if not updated_pids:
            return {}
        return self._sum_products_stock(active_conn, updated_pids)

    def restock_branch_items(
        self,
        ctx: CompanyContext,
        *,
        branch_id: UUID,
        items: list[tuple[UUID, int]],
        conn: TransactionHandle,
    ) -> dict[UUID, int]:
        active_conn = narrow_connection(conn)
        if active_conn is None:
            raise TypeError("Expected SQLAlchemy Connection, got None")
        if not items or not table_exists(active_conn, ctx.schema_name, "branch_inventory"):
            return {}
        qty_by_product: dict[UUID, int] = {}
        for pid, qty in items:
            qty_by_product[pid] = qty_by_product.get(pid, 0) + int(qty)

        db = orm_session(active_conn)
        sorted_pids = sorted(qty_by_product.keys())
        for pid in sorted_pids:
            restock_qty = qty_by_product[pid]
            db.execute(
                pg_insert(BranchInventoryModel)
                .values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    branch_id=branch_id,
                    product_id=pid,
                    stock_qty=restock_qty,
                )
                .on_conflict_do_update(
                    index_elements=[
                        BranchInventoryModel.branch_id,
                        BranchInventoryModel.product_id,
                    ],
                    set_={
                        "stock_qty": BranchInventoryModel.stock_qty + restock_qty,
                        "updated_at": func.now(),
                    },
                )
            )
        return self._sum_products_stock(active_conn, sorted_pids)
