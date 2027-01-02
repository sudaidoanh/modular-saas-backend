from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, case, func, insert, select, update

from app.modules.commerce.public import list_customer_orders_with_items_and_refunds_paginated
from app.modules.lookup.public import list_customer_lookup_orders_paginated
from app.organization.branches.public import get_branches_by_ids
from app.organization.customer_portal.infrastructure.models import CustomerOtpCodeModel
from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    control_read_session,
    control_session,
    narrow_connection,
)


class SqlAlchemyCustomerPortalRepository:
    def store_otp_challenge(
        self,
        ctx: CompanyContext,
        norm_email: str,
        code_hash: str,
    ) -> None:
        lowered_email = norm_email.lower()
        with control_session() as conn:
            db = orm_session(conn)
            db.execute(
                update(CustomerOtpCodeModel)
                .where(
                    CustomerOtpCodeModel.company_id == ctx.company_id,
                    func.lower(CustomerOtpCodeModel.email) == lowered_email,
                    CustomerOtpCodeModel.consumed_at.is_(None),
                )
                .values(consumed_at=func.now())
            )
            db.execute(
                insert(CustomerOtpCodeModel).values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    email=norm_email,
                    code_hash=code_hash,
                    expires_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 10, 0),
                )
            )

    def consume_otp_challenge(
        self,
        ctx: CompanyContext,
        norm_email: str,
        code_hash: str,
        *,
        max_failed_attempts: int = 5,
    ) -> bool:
        lowered_email = norm_email.lower()
        with control_session() as conn:
            db = orm_session(conn)
            latest_match = (
                select(CustomerOtpCodeModel.id)
                .where(
                    CustomerOtpCodeModel.company_id == ctx.company_id,
                    func.lower(CustomerOtpCodeModel.email) == lowered_email,
                    CustomerOtpCodeModel.code_hash == code_hash,
                    CustomerOtpCodeModel.consumed_at.is_(None),
                    CustomerOtpCodeModel.expires_at > func.now(),
                    CustomerOtpCodeModel.failed_attempts < max_failed_attempts,
                )
                .order_by(CustomerOtpCodeModel.created_at.desc())
                .limit(1)
                .scalar_subquery()
            )
            consumed = db.scalar(
                update(CustomerOtpCodeModel)
                .where(
                    CustomerOtpCodeModel.id == latest_match,
                    CustomerOtpCodeModel.consumed_at.is_(None),
                    CustomerOtpCodeModel.expires_at > func.now(),
                    CustomerOtpCodeModel.failed_attempts < max_failed_attempts,
                )
                .values(consumed_at=func.now())
                .returning(CustomerOtpCodeModel.id)
            )
            if consumed is not None:
                return True

            latest_active = (
                select(CustomerOtpCodeModel.id)
                .where(
                    CustomerOtpCodeModel.company_id == ctx.company_id,
                    func.lower(CustomerOtpCodeModel.email) == lowered_email,
                    CustomerOtpCodeModel.consumed_at.is_(None),
                    CustomerOtpCodeModel.expires_at > func.now(),
                )
                .order_by(CustomerOtpCodeModel.created_at.desc())
                .limit(1)
                .scalar_subquery()
            )
            db.execute(
                update(CustomerOtpCodeModel)
                .where(
                    CustomerOtpCodeModel.id == latest_active,
                    CustomerOtpCodeModel.consumed_at.is_(None),
                )
                .values(
                    failed_attempts=CustomerOtpCodeModel.failed_attempts + 1,
                    consumed_at=case(
                        (
                            CustomerOtpCodeModel.failed_attempts + 1 >= max_failed_attempts,
                            func.now(),
                        ),
                        else_=CustomerOtpCodeModel.consumed_at,
                    ),
                )
            )
        return False

    def count_active_otp_challenges(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> int:
            return int(
                orm_session(active_conn).scalar(
                    select(func.count())
                    .select_from(CustomerOtpCodeModel)
                    .where(
                        CustomerOtpCodeModel.company_id == ctx.company_id,
                        CustomerOtpCodeModel.consumed_at.is_(None),
                        CustomerOtpCodeModel.expires_at > func.now(),
                    )
                )
                or 0
            )

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def list_orders(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        if not ctx.has_module(ModuleKey.COMMERCE):
            return []
        items, _total = self.list_orders_paginated(ctx, customer_email, page=1, page_size=50)
        return items

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        if not ctx.has_module(ModuleKey.COMMERCE):
            return [], 0
        with company_read_only_session(ctx) as conn:
            raw_orders, total_count = list_customer_orders_with_items_and_refunds_paginated(
                ctx,
                customer_email=customer_email,
                page=page,
                page_size=page_size,
                conn=conn,
            )
            if not raw_orders:
                return [], total_count

            branch_ids = [
                UUID(str(o["branch_id"])) for o in raw_orders if o.get("branch_id") is not None
            ]
            branch_map = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}

        result: list[dict[str, Any]] = []
        for order in raw_orders:
            raw_bid = order.get("branch_id")
            bid_uuid = UUID(str(raw_bid)) if raw_bid is not None else None
            branch_name = (
                str(branch_map[bid_uuid]["name"])
                if bid_uuid is not None and bid_uuid in branch_map
                else ""
            )
            result.append(
                {
                    "id": str(order["id"]),
                    "order_number": str(order["order_number"]),
                    "branch_name": branch_name,
                    "status": str(order["status"]),
                    "payment_status": str(order["payment_status"]),
                    "total_cents": int(order["total_cents"]),
                    "refunded_cents": int(order["refunded_cents"]),
                    "currency": str(order["currency"]),
                    "created_at": str(order["created_at"]),
                    "items": list(order.get("items", [])),
                    "refunds": list(order.get("refunds", [])),
                }
            )
        return result, total_count

    def list_lookups(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        if not ctx.has_module(ModuleKey.LOOKUP):
            return []
        items, _total = self.list_lookups_paginated(ctx, customer_email, page=1, page_size=50)
        return items

    def list_lookups_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        if not ctx.has_module(ModuleKey.LOOKUP):
            return [], 0
        return list_customer_lookup_orders_paginated(
            ctx,
            requester_email=customer_email,
            page=page,
            page_size=page_size,
        )
