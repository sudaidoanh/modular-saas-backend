from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.accounting import public as accounting_public
from app.modules.accounting.application.service import AccountingApplicationService
from app.modules.accounting.domain.entities import BalancedJournalDraft, JournalLineSpec
from app.modules.async_jobs.application.service import AsyncJobsApplicationService
from app.modules.blog.application.service import BlogApplicationService
from app.modules.commerce.application.service import CommerceApplicationService
from app.modules.commerce.domain.entities import OrderLineInput
from app.modules.commerce.domain.rules import (
    assert_product_branch_mutable,
    compute_order_totals,
    resolve_branch_scope,
)
from app.modules.hrm.application.service import HrmApplicationService
from app.modules.hrm.domain.entities import (
    PayrollSummary,
    validate_base_salary_cents,
    validate_pay_month,
)
from app.modules.inventory.application.service import InventoryApplicationService
from app.modules.inventory.domain.entities import StockAdjustmentSpec, StockTransferSpec
from app.modules.lookup.application.service import LookupApplicationService
from app.modules.lookup.domain.rules import (
    validate_lookup_price_cents,
    validate_lookup_record_payload,
)
from app.shared_kernel.domain.constants import (
    PLATFORM_COMMISSION_RATE_BPS,
    JobStatus,
    ModuleKey,
    PaymentEventType,
    Role,
)
from app.shared_kernel.domain.exceptions import ForbiddenRoleError, ValidationError
from app.shared_kernel.domain.ports import QueueMessage, StoredObject, TransactionHandle
from app.shared_kernel.domain.value_objects import (
    AuthPrincipal,
    CompanyContext,
    MembershipClaim,
)


def _make_ctx() -> CompanyContext:
    return CompanyContext(
        company_id=uuid4(),
        slug="pure-test-co",
        name="Pure Test Co",
        industry="retail",
        schema_name="tenant_pure_test_co",
        plan_code="enterprise",
        enabled_modules=frozenset(ModuleKey),
        max_branches=10,
        owner_email="owner@pure-test.local",
    )


def _make_principal(
    slug: str = "pure-test-co",
    *,
    role: Role = Role.COMPANY_OWNER,
    branch_id: str | None = None,
) -> AuthPrincipal:
    return AuthPrincipal(
        user_id=uuid4(),
        email="owner@pure-test.local",
        full_name="Pure Owner",
        is_platform_admin=False,
        memberships={slug: MembershipClaim(role=role, branch_id=branch_id)},
    )


# ---------------------------------------------------------------------------
# 1. Accounting Domain + Pure Fake Port
# ---------------------------------------------------------------------------


class _FakeAccountingRepository:
    def __init__(self) -> None:
        self.posted_journals: list[dict[str, Any]] = []
        self.period_locks: list[dict[str, Any]] = []

    def seed_chart_of_accounts(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> None:
        _ = ctx, conn

    def post_balanced_journal(
        self,
        ctx: CompanyContext,
        branch_id: UUID | None,
        reference_type: str,
        reference_id: UUID,
        description: str,
        lines: list[tuple[str, int, int, str]],
        entry_date: date | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = ctx, conn
        record = {
            "id": str(uuid4()),
            "branch_id": str(branch_id) if branch_id else None,
            "reference_type": reference_type,
            "reference_id": str(reference_id),
            "description": description,
            "lines": list(lines),
            "entry_date": entry_date.isoformat() if entry_date else None,
            "total_debit_cents": sum(dr for _, dr, _, _ in lines),
            "total_credit_cents": sum(cr for _, _, cr, _ in lines),
        }
        self.posted_journals.append(record)
        return record

    def get_trial_balance(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        _ = ctx, branch_id, date_from, date_to
        return {"balanced": True, "trial_balance": [], "recent_entries": self.posted_journals}

    def list_journals_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, branch_id, date_from, date_to, page, page_size
        return list(self.posted_journals), len(self.posted_journals)

    def get_financial_statements(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        _ = ctx, branch_id, date_from, date_to
        return {"profit_and_loss": {}, "balance_sheet": {"balanced": True}}

    def list_period_locks(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        _ = ctx
        return list(self.period_locks)

    def create_period_lock(
        self,
        ctx: CompanyContext,
        period_month: str,
        locked_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]:
        _ = ctx
        lock = {
            "period_month": period_month,
            "locked_by_email": locked_by_email,
            "actor_role": actor_role,
        }
        self.period_locks.append(lock)
        return lock

    def delete_period_lock(
        self,
        ctx: CompanyContext,
        period_month: str,
        actor_email: str = "system",
        actor_role: str = "",
    ) -> None:
        _ = ctx, actor_email, actor_role
        self.period_locks = [lk for lk in self.period_locks if lk["period_month"] != period_month]

    def get_journal_entry_numbers_by_ids(
        self,
        ctx: CompanyContext,
        entry_ids: Iterable[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, str]:
        _ = ctx, entry_ids, conn
        return {}

    def count_journal_entries(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        _ = ctx, conn
        return len(self.posted_journals)


def test_accounting_balanced_journal_draft_and_pure_service() -> None:
    draft = BalancedJournalDraft(
        description="Opening capital",
        lines=(
            JournalLineSpec(account_code="1120", debit_cents=50_000, credit_cents=0, memo="Cash"),
            JournalLineSpec(account_code="3100", debit_cents=0, credit_cents=50_000, memo="Equity"),
        ),
        entry_date=date(2026, 3, 15),
    )
    assert draft.total_debit_cents == 50_000
    assert draft.total_credit_cents == 50_000

    with pytest.raises(ValidationError, match="Unbalanced"):
        BalancedJournalDraft.from_tuples(
            description="Unbalanced",
            lines=[("1120", 10_000, 0, "dr"), ("4000", 0, 9_500, "cr")],
        )

    with pytest.raises(ValidationError, match="at least 2 lines"):
        BalancedJournalDraft.from_tuples(
            description="Too few lines",
            lines=[("1120", 10_000, 10_000, "single")],
        )

    with pytest.raises(ValidationError, match=">= 0"):
        JournalLineSpec(account_code="1120", debit_cents=-100, credit_cents=0)

    with pytest.raises(ValidationError, match=">= 0"):
        JournalLineSpec(account_code="4000", debit_cents=0, credit_cents=-1)

    with pytest.raises(ValidationError, match="non-zero"):
        BalancedJournalDraft.from_tuples(
            description="All zero",
            lines=[("1120", 0, 0, ""), ("4000", 0, 0, "")],
        )

    repo = _FakeAccountingRepository()
    svc = AccountingApplicationService(accounting=repo)
    ctx = _make_ctx()
    principal = _make_principal()

    # Service enforces BalancedJournalDraft BEFORE calling repository
    with pytest.raises(ValidationError, match="Unbalanced"):
        svc.create_manual_journal(
            ctx,
            branch_id=None,
            description="Bad manual entry",
            lines=[("1120", 500, 0, "dr"), ("4000", 0, 400, "cr")],
        )
    assert repo.posted_journals == []

    created = svc.create_manual_journal(
        ctx,
        branch_id=None,
        description="Good manual entry",
        lines=[("1120", 2_500, 0, "dr"), ("4000", 0, 2_500, "cr")],
        entry_date=date(2026, 3, 20),
    )
    assert created["total_debit_cents"] == 2_500
    assert len(repo.posted_journals) == 1

    lock = svc.create_period_lock(ctx, period_month="2026-03", principal=principal)
    assert lock["actor_role"] == Role.COMPANY_OWNER.value
    assert len(svc.list_period_locks(ctx)) == 1
    svc.delete_period_lock(ctx, period_month="2026-03", principal=principal)
    assert svc.list_period_locks(ctx) == []


# ---------------------------------------------------------------------------
# 2. Commerce Domain + Pure Fake Ports
# ---------------------------------------------------------------------------


class _FakeCatalogRepository:
    def __init__(self) -> None:
        self.products: dict[UUID, dict[str, Any]] = {}
        self.categories: dict[UUID, dict[str, Any]] = {}

    def list_categories(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return list(self.categories.values())

    def list_categories_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        is_visible: bool | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, q, is_visible, page, page_size
        vals = list(self.categories.values())
        return vals, len(vals)

    def get_category(self, ctx: CompanyContext, category_id: UUID) -> dict[str, Any]:
        _ = ctx
        return self.categories[category_id]

    def create_category(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        _ = ctx
        cid = uuid4()
        rec = {**data, "id": str(cid)}
        self.categories[cid] = rec
        return rec

    def update_category(
        self, ctx: CompanyContext, category_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        _ = ctx
        self.categories[category_id] = {**self.categories[category_id], **data}
        return self.categories[category_id]

    def delete_category(self, ctx: CompanyContext, category_id: UUID) -> None:
        _ = ctx
        self.categories.pop(category_id, None)

    def get_product(self, ctx: CompanyContext, product_id: UUID) -> dict[str, Any]:
        _ = ctx
        return self.products[product_id]

    def list_products(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        branch_id: str | None = None,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, category_slug, branch_id, conn
        return list(self.products.values())

    def list_products_paginated(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        category_id: str | None = None,
        branch_id: str | None = None,
        q: str | None = None,
        active_only: bool = False,
        page: int = 1,
        page_size: int = 50,
        *,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, category_slug, category_id, q, active_only, page, page_size, conn
        items = [
            p
            for p in self.products.values()
            if branch_id is None or p.get("branch_id") in (branch_id, None)
        ]
        return items, len(items)

    def get_public_product_by_sku(
        self, ctx: CompanyContext, sku: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        _ = ctx
        for prod in self.products.values():
            if prod["sku"] == sku:
                return prod, []
        raise KeyError(sku)

    def get_product_branch_id(self, ctx: CompanyContext, product_id: UUID) -> str | None:
        _ = ctx
        val = self.products[product_id].get("branch_id")
        return str(val) if val is not None else None

    def create_product(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        _ = ctx
        pid = uuid4()
        rec = {**data, "id": str(pid)}
        self.products[pid] = rec
        return rec

    def update_product(
        self, ctx: CompanyContext, product_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        _ = ctx
        self.products[product_id] = {**self.products[product_id], **data}
        return self.products[product_id]

    def delete_product(self, ctx: CompanyContext, product_id: UUID) -> None:
        _ = ctx
        self.products.pop(product_id, None)

    def list_public_sitemap_products(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return []

    def count_catalog_summary(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> dict[str, int]:
        _ = ctx, conn
        return {"categories": len(self.categories), "products": len(self.products)}

    def get_product_by_id(
        self, ctx: CompanyContext, product_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None:
        _ = ctx, conn
        return self.products.get(product_id)

    def get_products_by_ids(
        self,
        ctx: CompanyContext,
        product_ids: Iterable[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]:
        _ = ctx, conn
        return {pid: self.products[pid] for pid in product_ids if pid in self.products}

    def list_active_products_brief(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return list(self.products.values())

    def sync_product_total_stock(
        self,
        ctx: CompanyContext,
        *,
        product_id: UUID,
        total_stock_qty: int,
        conn: TransactionHandle,
    ) -> None:
        _ = ctx, product_id, total_stock_qty, conn

    def search_product_ids(
        self, ctx: CompanyContext, *, q: str, conn: TransactionHandle | None = None
    ) -> list[UUID]:
        _ = ctx, q, conn
        return []

    def bulk_upsert_products_from_csv(
        self,
        ctx: CompanyContext,
        *,
        rows: list[dict[str, Any]],
        actor_email: str,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]:
        _ = ctx, actor_email, conn
        return {"imported_rows": len(rows)}


class _FakeOrderRepository:
    def __init__(self) -> None:
        self.orders: dict[UUID, dict[str, Any]] = {}
        self.refunds: dict[UUID, list[dict[str, Any]]] = {}

    def create_order(
        self,
        ctx: CompanyContext,
        branch_id: str | None,
        customer_name: str,
        customer_email: str,
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        _ = ctx
        oid = uuid4()
        rec = {
            "order_id": str(oid),
            "branch_id": branch_id or str(uuid4()),
            "customer_name": customer_name,
            "customer_email": customer_email,
            "items": items,
            "status": "pending_payment",
        }
        self.orders[oid] = rec
        return rec

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, q, status, page, page_size
        vals = [o for o in self.orders.values() if branch_id is None or o["branch_id"] == branch_id]
        return vals, len(vals)

    def get_order_detail(self, ctx: CompanyContext, order_id: UUID) -> dict[str, Any]:
        _ = ctx
        return self.orders[order_id]

    def get_order_branch_id(self, ctx: CompanyContext, order_id: UUID) -> str:
        _ = ctx
        return str(self.orders[order_id]["branch_id"])

    def update_order_status(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        status: str,
        notes: str | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        _ = ctx, expected_version
        self.orders[order_id]["status"] = status
        if notes is not None:
            self.orders[order_id]["notes"] = notes
        return self.orders[order_id]

    def list_order_refunds(self, ctx: CompanyContext, order_id: UUID) -> list[dict[str, Any]]:
        _ = ctx
        return list(self.refunds.get(order_id, []))

    def refund_order(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        amount_cents: int,
        reason: str,
        restock_items: bool,
        refunded_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]:
        _ = ctx
        entry = {
            "order_id": str(order_id),
            "amount_cents": amount_cents,
            "reason": reason,
            "restock_items": restock_items,
            "refunded_by_email": refunded_by_email,
            "actor_role": actor_role,
        }
        self.refunds.setdefault(order_id, []).append(entry)
        return entry

    def settle_order_from_webhook(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        *,
        event_type: str,
        commission_rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = ctx, order_id, event_type, commission_rate_bps, conn
        return {}

    def aggregate_orders_for_billing(
        self,
        ctx: CompanyContext,
        *,
        period_start: datetime,
        period_end: datetime,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = ctx, period_start, period_end, conn
        return {
            "gross_sales_cents": 0,
            "refunds_cents": 0,
            "net_sales_cents": 0,
            "by_branch": [],
        }

    def list_customer_orders_with_items_and_refunds_paginated(
        self,
        ctx: CompanyContext,
        *,
        customer_email: str,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, customer_email, page, page_size, conn
        return [], 0

    def count_order_summary(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> dict[str, int]:
        _ = ctx, conn
        return {"orders": len(self.orders), "paid_orders": 0, "revenue_cents": 0}

    def export_orders_rows(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return []


def test_commerce_order_totals_branch_rules_and_pure_service() -> None:
    totals = compute_order_totals(
        [
            OrderLineInput(product_id=uuid4(), quantity=2, unit_price_cents=12_500),
            OrderLineInput(product_id=uuid4(), quantity=1, unit_price_cents=5_000),
        ]
    )
    assert totals.subtotal_cents == 30_000
    assert totals.commission_rate_bps == PLATFORM_COMMISSION_RATE_BPS == 100
    assert totals.commission_cents == 300
    assert totals.item_count == 2

    with pytest.raises(ValidationError):
        compute_order_totals([])
    with pytest.raises(ValidationError):
        OrderLineInput(product_id=uuid4(), quantity=0, unit_price_cents=100)
    with pytest.raises(ValidationError):
        OrderLineInput(product_id=uuid4(), quantity=1, unit_price_cents=-5)

    ctx = _make_ctx()
    branch_a = str(uuid4())
    branch_b = str(uuid4())
    mgr = _make_principal(ctx.slug, role=Role.BRANCH_MANAGER, branch_id=branch_a)

    assert resolve_branch_scope(mgr, ctx.slug, None) == branch_a
    with pytest.raises(ForbiddenRoleError):
        resolve_branch_scope(mgr, ctx.slug, branch_b)
    with pytest.raises(ForbiddenRoleError):
        assert_product_branch_mutable(mgr, ctx.slug, None)

    catalog = _FakeCatalogRepository()
    orders = _FakeOrderRepository()
    svc = CommerceApplicationService(catalog=catalog, orders=orders)

    created = svc.create_product(
        ctx,
        {
            "sku": "PURE-01",
            "name": "Pure Item",
            "price_cents": 1_500,
            "translations": {"vi": {"name": "San Pham"}},
        },
        principal=mgr,
    )
    assert created["branch_id"] == branch_a
    items_vi, total = svc.list_products_paginated(ctx, principal=mgr, lang="vi", localize=True)
    assert total == 1
    assert items_vi[0]["name"] == "San Pham"

    # Company-wide product cannot be mutated by branch manager
    global_prod = svc.create_product(ctx, {"sku": "GLOBAL-1", "name": "Global", "branch_id": None})
    with pytest.raises(ForbiddenRoleError):
        svc.update_product(ctx, UUID(global_prod["id"]), {"name": "Hacked"}, principal=mgr)

    # Order creation & branch-scoped refund
    order = svc.create_order(
        ctx,
        branch_id=branch_a,
        customer_name="Alice",
        customer_email="alice@example.com",
        items=[{"product_id": created["id"], "quantity": 1}],
    )
    refund = svc.refund_order(
        ctx,
        UUID(order["order_id"]),
        amount_cents=500,
        reason="Damaged",
        restock_items=False,
        principal=mgr,
    )
    assert refund["actor_role"] == Role.BRANCH_MANAGER.value


# ---------------------------------------------------------------------------
# 3. Inventory Domain + Pure Fake Port
# ---------------------------------------------------------------------------


class _FakeInventoryRepository:
    def __init__(self) -> None:
        self.stock: dict[tuple[str, str], int] = {}
        self.transfers: list[dict[str, Any]] = []

    def list_inventory(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, branch_id, product_id, q
        return [
            {"branch_id": b, "product_id": p, "stock_qty": qty}
            for (b, p), qty in self.stock.items()
        ]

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
        _ = page, page_size
        rows = self.list_inventory(ctx, branch_id=branch_id, product_id=product_id, q=q)
        return rows, len(rows)

    def upsert_stock(
        self, ctx: CompanyContext, branch_id: str, product_id: str, stock_qty: int
    ) -> dict[str, Any]:
        _ = ctx
        self.stock[(branch_id, product_id)] = stock_qty
        return {"branch_id": branch_id, "product_id": product_id, "stock_qty": stock_qty}

    def list_transfers(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, branch_id
        return list(self.transfers)

    def list_transfers_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, branch_id, page, page_size
        return list(self.transfers), len(self.transfers)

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
        _ = ctx
        record = {
            "product_id": product_id,
            "from_branch_id": from_branch_id,
            "to_branch_id": to_branch_id,
            "quantity": quantity,
            "notes": notes,
            "transferred_by_email": transferred_by_email,
            "actor_role": actor_role,
        }
        self.transfers.append(record)
        return record

    def get_branch_stock_map(
        self,
        ctx: CompanyContext,
        *,
        product_ids: Iterable[UUID],
        branch_id: UUID | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, int]:
        _ = ctx, product_ids, branch_id, conn
        return {}

    def list_product_branch_stocks(
        self, ctx: CompanyContext, *, product_id: UUID, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, product_id, conn
        return []

    def ensure_initial_stock(
        self,
        ctx: CompanyContext,
        *,
        product_id: UUID,
        branch_id: UUID,
        stock_qty: int,
        conn: TransactionHandle | None = None,
    ) -> None:
        _ = ctx, product_id, branch_id, stock_qty, conn

    def reserve_branch_stock(
        self,
        ctx: CompanyContext,
        *,
        branch_id: UUID,
        items: list[tuple[UUID, int]],
        conn: TransactionHandle,
        product_names: dict[UUID, str] | None = None,
    ) -> dict[UUID, int]:
        _ = ctx, branch_id, items, conn, product_names
        return {}

    def restock_branch_items(
        self,
        ctx: CompanyContext,
        *,
        branch_id: UUID,
        items: list[tuple[UUID, int]],
        conn: TransactionHandle,
    ) -> dict[UUID, int]:
        _ = ctx, branch_id, items, conn
        return {}


def test_inventory_domain_specs_and_pure_service() -> None:
    b1, b2, prod = uuid4(), uuid4(), uuid4()
    assert StockAdjustmentSpec(branch_id=b1, product_id=prod, stock_qty=0).stock_qty == 0
    with pytest.raises(ValidationError, match="stock_qty must be >= 0"):
        StockAdjustmentSpec(branch_id=b1, product_id=prod, stock_qty=-1)

    assert (
        StockTransferSpec(product_id=prod, from_branch_id=b1, to_branch_id=b2, quantity=5).quantity
        == 5
    )
    with pytest.raises(ValidationError, match="greater than zero"):
        StockTransferSpec(product_id=prod, from_branch_id=b1, to_branch_id=b2, quantity=0)
    with pytest.raises(ValidationError, match="must differ"):
        StockTransferSpec(product_id=prod, from_branch_id=b1, to_branch_id=b1, quantity=2)

    repo = _FakeInventoryRepository()
    svc = InventoryApplicationService(inventory=repo)
    ctx = _make_ctx()
    principal = _make_principal()

    with pytest.raises(ValidationError):
        svc.upsert_stock(ctx, branch_id=str(b1), product_id=str(prod), stock_qty=-3)
    assert repo.stock == {}

    upserted = svc.upsert_stock(ctx, branch_id=str(b1), product_id=str(prod), stock_qty=25)
    assert upserted["stock_qty"] == 25

    with pytest.raises(ValidationError):
        svc.transfer_stock(
            ctx,
            product_id=str(prod),
            from_branch_id=str(b1),
            to_branch_id=str(b1),
            quantity=3,
            notes="invalid",
            principal=principal,
        )
    assert repo.transfers == []

    xfer = svc.transfer_stock(
        ctx,
        product_id=str(prod),
        from_branch_id=str(b1),
        to_branch_id=str(b2),
        quantity=5,
        notes="  rebalance  ",
        principal=principal,
    )
    assert xfer["notes"] == "rebalance"
    assert xfer["actor_role"] == Role.COMPANY_OWNER.value


# ---------------------------------------------------------------------------
# 4. HRM Domain + Pure Fake Port
# ---------------------------------------------------------------------------


class _FakeHrmRepository:
    def __init__(self) -> None:
        self.employees: dict[UUID, dict[str, Any]] = {}
        self.runs: list[dict[str, Any]] = []

    def get_employee(self, ctx: CompanyContext, employee_id: UUID) -> dict[str, Any]:
        _ = ctx
        return self.employees[employee_id]

    def list_employees_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, branch_id, q, status, page, page_size
        vals = list(self.employees.values())
        return vals, len(vals)

    def get_employee_branch_id(self, ctx: CompanyContext, employee_id: UUID) -> str:
        _ = ctx
        return str(self.employees[employee_id]["branch_id"])

    def create_employee(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        _ = ctx
        eid = uuid4()
        rec = {**data, "id": str(eid)}
        self.employees[eid] = rec
        return rec

    def update_employee(
        self, ctx: CompanyContext, employee_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        _ = ctx
        self.employees[employee_id] = {**self.employees[employee_id], **data}
        return self.employees[employee_id]

    def delete_employee(self, ctx: CompanyContext, employee_id: UUID) -> None:
        _ = ctx
        self.employees.pop(employee_id, None)

    def list_payroll_runs(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, branch_id
        return list(self.runs)

    def list_payroll_runs_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        pay_month: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, branch_id, pay_month, page, page_size
        return list(self.runs), len(self.runs)

    def run_monthly_payroll(
        self,
        ctx: CompanyContext,
        pay_month: str,
        branch_id: str | None,
        run_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]:
        _ = ctx
        total = sum(int(e["monthly_salary_cents"]) for e in self.employees.values())
        run = {
            "id": str(uuid4()),
            "pay_month": pay_month,
            "branch_id": branch_id,
            "employee_count": len(self.employees),
            "total_salary_cents": total,
            "run_by_email": run_by_email,
            "actor_role": actor_role,
        }
        self.runs.append(run)
        return run

    def count_employees(self, ctx: CompanyContext, *, conn: TransactionHandle | None = None) -> int:
        _ = ctx, conn
        return len(self.employees)


def test_hrm_payroll_summary_and_pure_service() -> None:
    summary = PayrollSummary.from_salaries(
        pay_month="2026-04",
        base_salaries_cents=[400_000, 350_000],
        deductions_cents=50_000,
    )
    assert summary.employee_count == 2
    assert summary.total_gross_cents == 750_000
    assert summary.total_net_cents == 700_000

    with pytest.raises(ValidationError):
        validate_base_salary_cents(-1)
    with pytest.raises(ValidationError):
        validate_pay_month("2026-13")
    with pytest.raises(ValidationError, match="total_net_cents must be >= 0"):
        PayrollSummary.from_salaries(
            pay_month="2026-04", base_salaries_cents=[100_000], deductions_cents=200_000
        )

    repo = _FakeHrmRepository()
    svc = HrmApplicationService(hrm=repo)
    ctx = _make_ctx()
    principal = _make_principal()

    with pytest.raises(ValidationError):
        svc.create_employee(ctx, {"full_name": "Bad", "monthly_salary_cents": -50})
    assert repo.employees == {}

    emp = svc.create_employee(
        ctx,
        {"full_name": "Ada Lovelace", "branch_id": str(uuid4()), "monthly_salary_cents": 500_000},
    )
    with pytest.raises(ValidationError):
        svc.update_employee(ctx, UUID(emp["id"]), {"monthly_salary_cents": -1})

    with pytest.raises(ValidationError):
        svc.run_monthly_payroll(ctx, pay_month="bad-month", branch_id=None, principal=principal)
    assert repo.runs == []

    run = svc.run_monthly_payroll(ctx, pay_month="2026-04", branch_id=None, principal=principal)
    assert run["total_salary_cents"] == 500_000


# ---------------------------------------------------------------------------
# 5. Lookup Domain + Pure Fake Port
# ---------------------------------------------------------------------------


class _FakeLookupRepository:
    def __init__(self) -> None:
        self.records: dict[UUID, dict[str, Any]] = {}

    def list_public_previews(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return list(self.records.values())

    def list_public_previews_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 20,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, q, category, page, page_size, conn
        vals = list(self.records.values())
        return vals, len(vals)

    def get_admin_record(self, ctx: CompanyContext, record_id: UUID) -> dict[str, Any]:
        _ = ctx
        return self.records[record_id]

    def list_admin_records(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        _ = ctx
        return list(self.records.values())

    def list_admin_records_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, q, category, page, page_size
        vals = list(self.records.values())
        return vals, len(vals)

    def create_record(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        _ = ctx
        rid = uuid4()
        rec = {**data, "id": str(rid)}
        self.records[rid] = rec
        return rec

    def update_record(
        self, ctx: CompanyContext, record_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        _ = ctx
        self.records[record_id] = {**self.records[record_id], **data}
        return self.records[record_id]

    def delete_record(self, ctx: CompanyContext, record_id: UUID) -> None:
        _ = ctx
        self.records.pop(record_id, None)

    def create_paid_lookup_order(
        self, ctx: CompanyContext, record_code: str, requester_email: str
    ) -> dict[str, Any]:
        _ = ctx
        return {"record_code": record_code, "requester_email": requester_email}

    def unlock_lookup_order_from_webhook(
        self,
        ctx: CompanyContext,
        lookup_order_id: UUID,
        *,
        event_type: str = PaymentEventType.SUCCEEDED.value,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = ctx, lookup_order_id, event_type, conn
        return {}

    def list_customer_lookup_orders_paginated(
        self,
        ctx: CompanyContext,
        *,
        requester_email: str,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, requester_email, page, page_size, conn
        return [], 0

    def count_records(self, ctx: CompanyContext, *, conn: TransactionHandle | None = None) -> int:
        _ = ctx, conn
        return len(self.records)


def test_lookup_rules_and_pure_service() -> None:
    assert validate_lookup_price_cents(0) == 0
    assert validate_lookup_price_cents(250) == 250
    with pytest.raises(ValidationError, match="query_fee_cents must be >= 0"):
        validate_lookup_price_cents(-10)
    with pytest.raises(ValidationError):
        validate_lookup_record_payload({"category": "x"}, partial=True)

    repo = _FakeLookupRepository()
    svc = LookupApplicationService(lookup=repo)
    ctx = _make_ctx()

    with pytest.raises(ValidationError):
        svc.create_record(
            ctx,
            {
                "record_code": "CERT-01",
                "category": "cert",
                "subject_name": "Test Subject",
                "query_fee_cents": -5,
            },
        )
    assert repo.records == {}

    rec = svc.create_record(
        ctx,
        {
            "record_code": "CERT-01",
            "category": "cert",
            "subject_name": "English Name",
            "summary": "Summary",
            "query_fee_cents": 300,
            "translations": {"vi": {"subject_name": "Ten Tieng Viet"}},
        },
    )
    previews = svc.list_public_previews(ctx, lang="vi")
    assert previews[0]["subject_name"] == "Ten Tieng Viet"

    with pytest.raises(ValidationError):
        svc.update_record(ctx, UUID(rec["id"]), {"query_fee_cents": -1})


# ---------------------------------------------------------------------------
# 6. Blog Pure Fake Port
# ---------------------------------------------------------------------------


class _FakeBlogRepository:
    def __init__(self) -> None:
        self.posts: dict[UUID, dict[str, Any]] = {}

    def list_posts(
        self,
        ctx: CompanyContext,
        published_only: bool = True,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return [p for p in self.posts.values() if not published_only or p.get("is_published", True)]

    def list_posts_paginated(
        self,
        ctx: CompanyContext,
        *,
        published_only: bool = False,
        is_published: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = is_published, q, page, page_size
        vals = self.list_posts(ctx, published_only=published_only, conn=conn)
        return vals, len(vals)

    def get_post(self, ctx: CompanyContext, post_id: UUID) -> dict[str, Any]:
        _ = ctx
        return self.posts[post_id]

    def get_published_post_by_slug(self, ctx: CompanyContext, slug: str) -> dict[str, Any]:
        _ = ctx
        for p in self.posts.values():
            if p["slug"] == slug:
                return p
        raise KeyError(slug)

    def create_post(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        _ = ctx
        pid = uuid4()
        rec = {**data, "id": str(pid)}
        self.posts[pid] = rec
        return rec

    def update_post(
        self, ctx: CompanyContext, post_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        _ = ctx
        self.posts[post_id] = {**self.posts[post_id], **data}
        return self.posts[post_id]

    def delete_post(self, ctx: CompanyContext, post_id: UUID) -> None:
        _ = ctx
        self.posts.pop(post_id, None)

    def list_public_sitemap_posts(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return []

    def count_posts(self, ctx: CompanyContext, *, conn: TransactionHandle | None = None) -> int:
        _ = ctx, conn
        return len(self.posts)


def test_blog_application_service_with_pure_fake_port() -> None:
    repo = _FakeBlogRepository()
    svc = BlogApplicationService(blog=repo)
    ctx = _make_ctx()

    created = svc.create_post(
        ctx,
        {
            "slug": "hello-clean-arch",
            "title": "Hello Clean Arch",
            "excerpt": "Excerpt",
            "content_md": "Body EN",
            "is_published": True,
            "translations": {"vi": {"title": "Xin Chao", "body": "Noi dung VI"}},
        },
    )
    items, total = svc.list_posts_paginated(ctx, published_only=True, lang="vi", localize=True)
    assert total == 1
    assert items[0]["title"] == "Xin Chao"
    assert items[0]["content_md"] == "Noi dung VI"

    svc.delete_post(ctx, UUID(created["id"]))
    assert svc.list_posts(ctx, published_only=False) == []


# ---------------------------------------------------------------------------
# 7. AsyncJobs Pure Fake Ports (Zero DB, Zero Redis, Zero FastAPI)
# ---------------------------------------------------------------------------


class _FakeStorage:
    provider_name = "fake"

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(
        self, bucket_kind: str, key: str, data: bytes, content_type: str = "text/csv"
    ) -> StoredObject:
        self.objects[(bucket_kind, key)] = data
        return StoredObject(
            bucket=bucket_kind,
            key=key,
            content_type=content_type,
            size_bytes=len(data),
            provider="fake",
            location=f"fake://{bucket_kind}/{key}",
        )

    def get_object(self, bucket_kind: str, key: str) -> bytes:
        return self.objects[(bucket_kind, key)]

    def health_info(self) -> dict[str, Any]:
        return {"provider": "fake"}


class _FakeQueue:
    provider_name = "fake"

    def __init__(self) -> None:
        self.lanes: dict[str, list[QueueMessage]] = {}
        self.dlq: dict[str, list[dict[str, Any]]] = {}

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str:
        mid = f"msg-{uuid4().hex[:8]}"
        self.lanes.setdefault(lane, []).append(
            QueueMessage(message_id=mid, queue_name=lane, payload=payload, receipt_handle=mid)
        )
        return mid

    def receive(self, lane: str, max_messages: int = 5) -> list[QueueMessage]:
        return list(self.lanes.get(lane, [])[:max_messages])

    def ack(self, lane: str, receipt_handle: str) -> None:
        self.lanes[lane] = [
            m for m in self.lanes.get(lane, []) if m.receipt_handle != receipt_handle
        ]

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str:
        did = f"dlq-{uuid4().hex[:8]}"
        self.dlq.setdefault(lane, []).append({"id": did, "payload": payload, "reason": reason})
        return did

    def list_dlq(self, lane: str) -> list[dict[str, Any]]:
        return list(self.dlq.get(lane, []))


class _FakeSecrets:
    provider_name = "fake"

    def describe_secret(self, logical_name: str) -> dict[str, Any]:
        return {"logical_name": logical_name}


class _FakeCloudServices:
    def __init__(self) -> None:
        self._storage = _FakeStorage()
        self._queue = _FakeQueue()
        self._secrets = _FakeSecrets()

    @property
    def provider(self) -> str:
        return "fake"

    @property
    def storage(self) -> _FakeStorage:
        return self._storage

    @property
    def queue(self) -> _FakeQueue:
        return self._queue

    @property
    def secrets(self) -> _FakeSecrets:
        return self._secrets


class _FakeMail:
    def send_email(
        self,
        to_email: str,
        subject: str,
        body_text: str,
        html_body: str | None = None,
    ) -> dict[str, Any]:
        _ = to_email, subject, body_text, html_body
        return {"sent": True}


class _FakeRequestContext:
    def __init__(self, request_id: str | None = "req-pure-001") -> None:
        self._request_id = request_id
        self._company_slug: str | None = None
        self._actor_email: str | None = None

    def get_request_id(self) -> str | None:
        return self._request_id

    def get_company_slug(self) -> str | None:
        return self._company_slug

    def get_actor_email(self) -> str | None:
        return self._actor_email

    def sanitize_or_generate_request_id(self, raw: str | None) -> str:
        return raw or "req-generated"

    @contextmanager
    def bind_request_context(
        self,
        *,
        request_id: str | None = None,
        company_slug: str | None = None,
        actor_email: str | None = None,
    ) -> Iterator[str]:
        prev = (self._request_id, self._company_slug, self._actor_email)
        self._request_id = request_id or self._request_id or "req-generated"
        self._company_slug = company_slug
        self._actor_email = actor_email
        try:
            yield self._request_id
        finally:
            self._request_id, self._company_slug, self._actor_email = prev


class _FakeAsyncJobsRepository:
    def __init__(self, export_rows: list[dict[str, Any]] | None = None) -> None:
        self.jobs: dict[UUID, dict[str, Any]] = {}
        self.imported_batches: list[list[dict[str, Any]]] = []
        self.export_rows = export_rows or []

    def create_import_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        cloud_provider: str,
        storage_bucket: str,
        storage_key: str,
        message_id: str,
        actor_email: str,
        request_id: str | None = None,
    ) -> None:
        _ = ctx
        self.jobs[job_id] = {
            "id": str(job_id),
            "status": JobStatus.QUEUED.value,
            "cloud_provider": cloud_provider,
            "storage_bucket": storage_bucket,
            "storage_key": storage_key,
            "message_id": message_id,
            "actor_email": actor_email,
            "request_id": request_id,
        }

    def create_export_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        cloud_provider: str,
        message_id: str,
        actor_email: str,
        request_id: str | None = None,
    ) -> None:
        _ = ctx
        self.jobs[job_id] = {
            "id": str(job_id),
            "status": JobStatus.QUEUED.value,
            "cloud_provider": cloud_provider,
            "message_id": message_id,
            "actor_email": actor_email,
            "request_id": request_id,
        }

    def import_products_and_complete_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        rows: list[dict[str, Any]],
        actor_email: str = "",
    ) -> dict[str, Any]:
        _ = ctx, actor_email
        self.imported_batches.append(rows)
        self.jobs[job_id]["status"] = JobStatus.COMPLETED.value
        return {"imported_rows": len(rows)}

    def list_orders_for_export(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        _ = ctx
        return list(self.export_rows)

    def mark_export_job_completed(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        storage_bucket: str,
        storage_key: str,
        summary: dict[str, Any],
    ) -> None:
        _ = ctx
        self.jobs[job_id].update(
            {
                "status": JobStatus.COMPLETED.value,
                "storage_bucket": storage_bucket,
                "storage_key": storage_key,
                "summary": summary,
            }
        )

    def mark_job_dead_lettered(
        self, ctx: CompanyContext, *, job_id: UUID, error_message: str
    ) -> None:
        _ = ctx
        self.jobs[job_id].update(
            {"status": JobStatus.DEAD_LETTERED.value, "error_message": error_message}
        )

    def list_recent_jobs(self, ctx: CompanyContext, *, limit: int = 30) -> list[dict[str, Any]]:
        _ = ctx
        return list(self.jobs.values())[:limit]

    def list_jobs_paginated(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        job_type: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, status, job_type, request_id, page, page_size
        vals = list(self.jobs.values())
        return vals, len(vals)

    def get_completed_export_storage_key(self, ctx: CompanyContext, job_id: UUID) -> str:
        _ = ctx
        return str(self.jobs[job_id]["storage_key"])

    def list_jobs_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, limit, conn
        return [j for j in self.jobs.values() if j.get("request_id") == request_id]

    def count_jobs(self, ctx: CompanyContext, *, conn: TransactionHandle | None = None) -> int:
        _ = ctx, conn
        return len(self.jobs)


def test_async_jobs_application_service_with_pure_fake_ports() -> None:
    ctx = _make_ctx()
    cloud = _FakeCloudServices()
    mail = _FakeMail()
    req_ctx = _FakeRequestContext("req-trace-99")
    jobs_repo = _FakeAsyncJobsRepository(
        export_rows=[
            {
                "order_number": "ORD-001",
                "customer_name": "=CMD|' /C calc'!A0",
                "customer_email": "buyer@example.com",
                "status": "paid",
                "payment_status": "paid",
                "total_cents": 10_000,
                "commission_cents": 100,
            }
        ]
    )
    svc = AsyncJobsApplicationService(
        jobs=jobs_repo,
        cloud=cloud,
        mail=mail,
        request_ctx=req_ctx,
    )

    imp = svc.enqueue_product_import(
        ctx,
        b"sku,name,description,price_cents,stock_qty\nSKU1,Widget,Desc,1200,5\n",
        "items.csv",
        "owner@pure-test.local",
    )
    assert imp["request_id"] == "req-trace-99"

    exp = svc.enqueue_order_export(ctx, "owner@pure-test.local")
    assert exp["status"] == JobStatus.QUEUED.value

    result = svc.process_pending(ctx)
    assert len(result["processed"]) == 2
    assert result["dead_lettered"] == []
    assert len(jobs_repo.imported_batches) == 1
    assert jobs_repo.imported_batches[0][0]["sku"] == "SKU1"

    filename, csv_bytes = svc.download_export(ctx, UUID(exp["job_id"]))
    assert filename.endswith(".csv")
    assert "'=CMD|' /C calc'!A0" in csv_bytes.decode("utf-8")


def test_public_gateway_rejects_bogus_transaction_handle_fail_closed() -> None:
    ctx = _make_ctx()
    bogus: Any = SimpleNamespace(info={})
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        accounting_public.count_journal_entries(ctx, conn=bogus)


def test_domain_entities_and_rules_reject_bool_float_str_and_trailing_newline() -> None:
    bad_values: tuple[Any, ...] = (True, False, 1.5, "100")
    sample_id = uuid4()
    other_id = uuid4()

    for bad in bad_values:
        with pytest.raises(ValidationError):
            JournalLineSpec(account_code="1120", debit_cents=bad, credit_cents=0)
        with pytest.raises(ValidationError):
            JournalLineSpec(account_code="4000", debit_cents=0, credit_cents=bad)
        with pytest.raises(ValidationError):
            OrderLineInput(product_id=sample_id, quantity=bad, unit_price_cents=100)
        with pytest.raises(ValidationError):
            OrderLineInput(product_id=sample_id, quantity=1, unit_price_cents=bad)
        with pytest.raises(ValidationError):
            compute_order_totals(
                [OrderLineInput(product_id=sample_id, quantity=1, unit_price_cents=100)],
                commission_rate_bps=bad,
            )
        with pytest.raises(ValidationError):
            StockAdjustmentSpec(branch_id=sample_id, product_id=other_id, stock_qty=bad)
        with pytest.raises(ValidationError):
            StockTransferSpec(
                product_id=sample_id,
                from_branch_id=sample_id,
                to_branch_id=other_id,
                quantity=bad,
            )
        with pytest.raises(ValidationError):
            validate_base_salary_cents(bad)
        with pytest.raises(ValidationError):
            validate_lookup_price_cents(bad)

    with pytest.raises(ValidationError):
        validate_pay_month("2026-04\n")
