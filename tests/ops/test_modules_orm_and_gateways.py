from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from scripts.check_architecture import Violation, classify_file, scan_file
from sqlalchemy import select, text

from app.modules.accounting.infrastructure.models import (
    AccountingPeriodLockModel,
    ChartOfAccountModel,
    JournalEntryModel,
    JournalLineModel,
)
from app.modules.async_jobs import public as async_jobs_public
from app.modules.async_jobs.infrastructure.models import AsyncJobModel
from app.modules.async_jobs.infrastructure.repository import SqlAlchemyAsyncJobsRepository
from app.modules.blog.infrastructure.models import BlogPostModel
from app.modules.commerce import public as commerce_public
from app.modules.commerce.infrastructure.catalog_repository import SqlAlchemyCatalogRepository
from app.modules.commerce.infrastructure.models import (
    CategoryModel,
    OrderItemModel,
    OrderModel,
    OrderRefundModel,
    ProductModel,
)
from app.modules.commerce.infrastructure.order_repository import SqlAlchemyOrderRepository
from app.modules.hrm.infrastructure.models import EmployeeModel, PayrollRunModel
from app.modules.hrm.infrastructure.repository import SqlAlchemyHrmRepository
from app.modules.inventory import public as inventory_public
from app.modules.inventory.infrastructure.models import (
    BranchInventoryModel,
    StockTransferModel,
)
from app.modules.inventory.infrastructure.repository import SqlAlchemyInventoryRepository
from app.modules.lookup.infrastructure.models import LookupOrderModel, LookupRecordModel
from app.organization.audit import public as audit_public
from app.organization.branches import public as branches_public
from app.organization.workspace import public as workspace_public
from app.platform.companies import public as companies_public
from app.shared_kernel.domain.constants import JobStatus, PaymentEventType, Role
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.company_ddl import (
    MODULE_TABLE_GROUPS,
    drop_company_schema,
)
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    company_session,
    owner_transaction,
)


def _write(root: Path, rel_path: str, content: str) -> Path:
    file_path = root / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    return file_path


def _rules(violations: list[Violation]) -> set[str]:
    return {v.rule for v in violations}


def _kuro_ctx() -> CompanyContext:
    ctx = companies_public.get_company_by_slug("kuro-group")
    assert ctx is not None
    return ctx


@contextmanager
def _ephemeral_starter_company() -> Iterator[CompanyContext]:
    slug = f"w4st-{uuid4().hex[:8]}"
    owner_email = f"owner-{slug}@example.test"
    ctx = companies_public.create_company_with_schema(
        slug=slug,
        name=f"Wave4 Starter {slug}",
        industry="services",
        owner_email=owner_email,
        plan_code="starter",
    )
    branches_public.ensure_default_branch(ctx)
    workspace_public.ensure_default_workspace_config(
        ctx,
        brand_name=ctx.name,
        tagline="Wave 4 starter tenant",
    )
    try:
        yield ctx
    finally:
        with owner_transaction() as conn:
            drop_company_schema(conn, ctx.schema_name)
        with admin_transaction() as conn:
            conn.execute(
                text("DELETE FROM public.schema_migration_history WHERE target_schema = :schema"),
                {"schema": ctx.schema_name},
            )
            conn.execute(
                text("DELETE FROM public.companies WHERE id = :cid"),
                {"cid": ctx.company_id},
            )


def test_all_17_business_module_orm_models_match_company_ddl_tables() -> None:
    """Every one of the 17 module tables in company_ddl.py has a dedicated ORM model."""
    declared_tables = {
        ChartOfAccountModel.__tablename__,
        JournalEntryModel.__tablename__,
        JournalLineModel.__tablename__,
        AccountingPeriodLockModel.__tablename__,
        BlogPostModel.__tablename__,
        LookupRecordModel.__tablename__,
        LookupOrderModel.__tablename__,
        EmployeeModel.__tablename__,
        PayrollRunModel.__tablename__,
        BranchInventoryModel.__tablename__,
        StockTransferModel.__tablename__,
        CategoryModel.__tablename__,
        ProductModel.__tablename__,
        OrderModel.__tablename__,
        OrderItemModel.__tablename__,
        OrderRefundModel.__tablename__,
        AsyncJobModel.__tablename__,
    }
    expected_tables = {t for group in MODULE_TABLE_GROUPS.values() for t in group}
    assert len(declared_tables) == 17
    assert declared_tables == expected_tables


def test_commerce_create_order_and_refund_atomic_cross_module_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus #2: failure in audit/outbox rolls back order, inventory, journal & billing."""
    ctx = _kuro_ctx()
    branches = branches_public.list_active_branches(ctx)
    assert len(branches) >= 1
    branch_id = str(branches[0]["id"])
    branch_uuid = UUID(branch_id)

    catalog = SqlAlchemyCatalogRepository()
    orders = SqlAlchemyOrderRepository()

    sku = f"W4RB-{uuid4().hex[:6].upper()}"
    prod = catalog.create_product(
        ctx,
        {
            "sku": sku,
            "name": "Wave4 Atomic Order Probe",
            "branch_id": branch_id,
            "price_cents": 5000,
            "stock_qty": 10,
        },
    )
    product_id = UUID(prod["id"])
    created_order_id: UUID | None = None
    probe_email = f"w4-rollback-{uuid4().hex[:8]}@example.test"

    try:
        # 1. Monkeypatch audit.public.record_audit_event to raise -> create_order must roll back
        #    orders, order_items, branch_inventory, AND products.stock_qty atomically!
        def _boom_audit(*_args: object, **_kwargs: object) -> dict[str, object]:
            raise RuntimeError("audit-gateway-boom")

        with monkeypatch.context() as mp:
            mp.setattr(audit_public, "record_audit_event", _boom_audit)
            with pytest.raises(RuntimeError, match="audit-gateway-boom"):
                orders.create_order(
                    ctx,
                    branch_id=branch_id,
                    customer_name="Rollback Buyer",
                    customer_email=probe_email,
                    items=[{"product_id": str(product_id), "quantity": 4}],
                )

        # Verify ZERO persistence across orders, order_items, branch_inventory, and products
        with company_session(ctx) as conn:
            db = orm_session(conn)
            assert (
                db.scalar(select(OrderModel).where(OrderModel.customer_email == probe_email))
                is None
            )
            assert (
                db.scalar(select(OrderItemModel).where(OrderItemModel.product_id == product_id))
                is None
            )
            p_row = db.scalar(select(ProductModel).where(ProductModel.id == product_id))
            assert p_row is not None
            assert int(p_row.stock_qty) == 10
            bi_row = db.scalar(
                select(BranchInventoryModel).where(
                    BranchInventoryModel.branch_id == branch_uuid,
                    BranchInventoryModel.product_id == product_id,
                )
            )
            assert bi_row is not None
            assert int(bi_row.stock_qty) == 10

        # 2. Succeed create_order + settle paid, then fail outbox inside refund_order:
        #    verify refund, restock, journal, audit ALL roll back and billing accrual is NOT called!
        ok_order = orders.create_order(
            ctx,
            branch_id=branch_id,
            customer_name="Rollback Buyer",
            customer_email=probe_email,
            items=[{"product_id": str(product_id), "quantity": 3}],
        )
        created_order_id = UUID(ok_order["order_id"])
        assert inventory_public.get_branch_stock_map(
            ctx, product_ids=[product_id], branch_id=branch_uuid
        ) == {product_id: 7}
        assert commerce_public.get_product_by_id(ctx, product_id) is not None
        assert commerce_public.get_product_by_id(ctx, product_id)["stock_qty"] == 7  # type: ignore[index]

        orders.settle_order_from_webhook(
            ctx,
            created_order_id,
            event_type=PaymentEventType.SUCCEEDED.value,
        )

        billing_called = False

        def _track_billing(*_args: object, **_kwargs: object) -> dict[str, object]:
            nonlocal billing_called
            billing_called = True
            return {}

        def _boom_outbox(*_args: object, **_kwargs: object) -> dict[str, object]:
            raise RuntimeError("outbox-gateway-boom")

        with monkeypatch.context() as mp:
            mp.setattr(audit_public, "enqueue_outbox_event", _boom_outbox)
            mp.setattr("app.platform.billing.public.record_commission_accrual", _track_billing)
            with pytest.raises(RuntimeError, match="outbox-gateway-boom"):
                orders.refund_order(
                    ctx=ctx,
                    order_id=created_order_id,
                    amount_cents=ok_order["total_cents"],
                    reason="Forced outbox rollback test",
                    restock_items=True,
                    refunded_by_email="owner@kuro.dev",
                    actor_role=Role.COMPANY_OWNER.value,
                )

        # Post-commit billing accrual must NOT have fired!
        assert billing_called is False

        # Refund row, stock restock, and refund journal must all be rolled back
        with company_session(ctx) as conn:
            db = orm_session(conn)
            assert (
                db.scalar(
                    select(OrderRefundModel).where(OrderRefundModel.order_id == created_order_id)
                )
                is None
            )
            order_row = db.scalar(select(OrderModel).where(OrderModel.id == created_order_id))
            assert order_row is not None
            assert int(order_row.refunded_cents) == 0
            assert order_row.payment_status == "paid"
            p_after = db.scalar(select(ProductModel).where(ProductModel.id == product_id))
            assert p_after is not None
            assert int(p_after.stock_qty) == 7
            bi_after = db.scalar(
                select(BranchInventoryModel).where(
                    BranchInventoryModel.branch_id == branch_uuid,
                    BranchInventoryModel.product_id == product_id,
                )
            )
            assert bi_after is not None
            assert int(bi_after.stock_qty) == 7
            refund_journal = db.scalar(
                select(JournalEntryModel).where(
                    JournalEntryModel.reference_type == "commerce_order_refund",
                    JournalEntryModel.description.ilike(f"%{ok_order['order_number']}%"),
                )
            )
            assert refund_journal is None

        # 3. Insufficient branch stock error surfaces human-readable product name
        with (
            pytest.raises(ValidationError, match="Wave4 Atomic Order Probe"),
            company_session(ctx) as conn,
        ):
            inventory_public.reserve_branch_stock(
                ctx,
                branch_id=branch_uuid,
                items=[(product_id, 999)],
                product_names={product_id: "Wave4 Atomic Order Probe"},
                conn=conn,
            )
    finally:
        with company_session(ctx) as conn:
            if created_order_id is not None:
                conn.execute(
                    text("DELETE FROM audit_logs WHERE resource_id = :oid"),
                    {"oid": str(created_order_id)},
                )
                conn.execute(
                    text("DELETE FROM outbox_events WHERE aggregate_id = :oid"),
                    {"oid": str(created_order_id)},
                )
                conn.execute(
                    text("DELETE FROM orders WHERE id = :oid"),
                    {"oid": created_order_id},
                )
            conn.execute(text("DELETE FROM products WHERE id = :pid"), {"pid": product_id})


def test_inventory_commerce_gateway_sync_and_atomic_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """upsert_stock & transfer_stock sync products.stock_qty atomically via commerce.public."""
    ctx = _kuro_ctx()
    branches = branches_public.list_active_branches(ctx)
    assert len(branches) >= 2
    branch_a_id = str(branches[0]["id"])
    branch_b_id = str(branches[1]["id"])
    branch_a_uuid = UUID(branch_a_id)
    branch_b_uuid = UUID(branch_b_id)

    catalog = SqlAlchemyCatalogRepository()
    inv = SqlAlchemyInventoryRepository()
    sku = f"W4INV-{uuid4().hex[:6].upper()}"
    prod = catalog.create_product(
        ctx,
        {
            "sku": sku,
            "name": "Wave4 Inventory Sync Probe",
            "branch_id": branch_a_id,
            "price_cents": 3200,
            "stock_qty": 12,
        },
    )
    product_id = UUID(prod["id"])
    transfer_ids: list[UUID] = []

    try:
        # 1. upsert_stock on Branch B updates branch_inventory AND syncs products.stock_qty (12+8)
        up = inv.upsert_stock(ctx, branch_b_id, str(product_id), 8)
        assert up["stock_qty"] == 8
        p_brief = commerce_public.get_product_by_id(ctx, product_id)
        assert p_brief is not None and p_brief["stock_qty"] == 20
        assert inventory_public.get_branch_stock_map(ctx, product_ids=[product_id]) == {
            product_id: 20
        }

        # 2. transfer_stock moves 5 units Branch A -> Branch B (A=7, B=13, total=20)
        tr = inv.transfer_stock(
            ctx,
            product_id=str(product_id),
            from_branch_id=branch_a_id,
            to_branch_id=branch_b_id,
            quantity=5,
            notes="Wave 4 gateway transfer",
            transferred_by_email="owner@kuro.dev",
            actor_role=Role.COMPANY_OWNER.value,
        )
        transfer_ids.append(UUID(tr["id"]))
        assert inventory_public.get_branch_stock_map(
            ctx, product_ids=[product_id], branch_id=branch_a_uuid
        ) == {product_id: 7}
        assert inventory_public.get_branch_stock_map(
            ctx, product_ids=[product_id], branch_id=branch_b_uuid
        ) == {product_id: 13}
        p_after_tr = commerce_public.get_product_by_id(ctx, product_id)
        assert p_after_tr is not None and p_after_tr["stock_qty"] == 20

        # 3. Failure in commerce.public.sync_product_total_stock rolls back upsert_stock
        def _boom_sync(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("sync-stock-boom")

        with monkeypatch.context() as mp:
            mp.setattr(commerce_public, "sync_product_total_stock", _boom_sync)
            with pytest.raises(RuntimeError, match="sync-stock-boom"):
                inv.upsert_stock(ctx, branch_a_id, str(product_id), 99)

        assert inventory_public.get_branch_stock_map(
            ctx, product_ids=[product_id], branch_id=branch_a_uuid
        ) == {product_id: 7}
        p_after_rb = commerce_public.get_product_by_id(ctx, product_id)
        assert p_after_rb is not None and p_after_rb["stock_qty"] == 20

        # 4. Failure in audit.public.record_audit_event rolls back transfer_stock
        def _boom_audit(*_args: object, **_kwargs: object) -> dict[str, object]:
            raise RuntimeError("transfer-audit-boom")

        with monkeypatch.context() as mp:
            mp.setattr(audit_public, "record_audit_event", _boom_audit)
            with pytest.raises(RuntimeError, match="transfer-audit-boom"):
                inv.transfer_stock(
                    ctx,
                    product_id=str(product_id),
                    from_branch_id=branch_a_id,
                    to_branch_id=branch_b_id,
                    quantity=2,
                    notes="Must rollback",
                    transferred_by_email="owner@kuro.dev",
                    actor_role=Role.COMPANY_OWNER.value,
                )

        assert inventory_public.get_branch_stock_map(
            ctx, product_ids=[product_id], branch_id=branch_a_uuid
        ) == {product_id: 7}
        assert inventory_public.get_branch_stock_map(
            ctx, product_ids=[product_id], branch_id=branch_b_uuid
        ) == {product_id: 13}

        # 5. list_product_branch_stocks & list_active_products_brief gateway checks
        branch_stocks = inventory_public.list_product_branch_stocks(ctx, product_id=product_id)
        assert len(branch_stocks) == 2
        active_briefs = commerce_public.list_active_products_brief(ctx)
        assert any(p["id"] == str(product_id) for p in active_briefs)
    finally:
        with company_session(ctx) as conn:
            for tid in transfer_ids:
                conn.execute(
                    text("DELETE FROM audit_logs WHERE resource_id = :tid"),
                    {"tid": str(tid)},
                )
            conn.execute(text("DELETE FROM products WHERE id = :pid"), {"pid": product_id})


def test_hrm_payroll_accounting_audit_gateway_atomicity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HRM payroll posts journal via accounting.public, audits via audit.public, and rolls back."""
    ctx = _kuro_ctx()
    branches = branches_public.list_active_branches(ctx)
    branch_id = str(branches[0]["id"])
    branch_uuid = UUID(branch_id)
    hrm = SqlAlchemyHrmRepository()

    # Use a deterministic far-future month unlikely to collide with seeded runs
    pay_month_ok = "2098-06"
    pay_month_rb = "2098-07"
    run_id: UUID | None = None
    journal_id: UUID | None = None

    try:
        # 1. Atomic rollback: if audit.public.record_audit_event raises, both payroll_runs AND
        #    journal_entries posted via accounting.public must roll back!
        def _boom_audit(*_args: object, **_kwargs: object) -> dict[str, object]:
            raise RuntimeError("hrm-audit-boom")

        with monkeypatch.context() as mp:
            mp.setattr(audit_public, "record_audit_event", _boom_audit)
            with pytest.raises(RuntimeError, match="hrm-audit-boom"):
                hrm.run_monthly_payroll(
                    ctx,
                    pay_month=pay_month_rb,
                    branch_id=branch_id,
                    run_by_email="owner@kuro.dev",
                    actor_role=Role.COMPANY_OWNER.value,
                )

        with company_session(ctx) as conn:
            db = orm_session(conn)
            assert (
                db.scalar(
                    select(PayrollRunModel).where(
                        PayrollRunModel.pay_month == pay_month_rb,
                        PayrollRunModel.branch_id == branch_uuid,
                    )
                )
                is None
            )
            assert (
                db.scalar(
                    select(JournalEntryModel).where(
                        JournalEntryModel.description.ilike(f"%{pay_month_rb}%")
                    )
                )
                is None
            )

        # 2. Normal payroll run succeeds and enriches entry_number via accounting.public
        posted = hrm.run_monthly_payroll(
            ctx,
            pay_month=pay_month_ok,
            branch_id=branch_id,
            run_by_email="owner@kuro.dev",
            actor_role=Role.COMPANY_OWNER.value,
        )
        run_id = UUID(posted["id"])
        journal_id = UUID(posted["journal_entry_id"]) if posted["journal_entry_id"] else None
        assert journal_id is not None
        assert posted["entry_number"] is not None

        runs, total = hrm.list_payroll_runs_paginated(
            ctx, branch_id=branch_id, pay_month=pay_month_ok
        )
        assert total == 1
        assert runs[0]["id"] == str(run_id)
        assert runs[0]["entry_number"] == posted["entry_number"]

        audit_hits = audit_public.list_recent_audit_logs(ctx, action="hrm.payroll_run", limit=20)
        assert any(a["resource_id"] == str(run_id) for a in audit_hits)
    finally:
        with company_session(ctx) as conn:
            if run_id is not None:
                conn.execute(
                    text("DELETE FROM audit_logs WHERE resource_id = :rid"),
                    {"rid": str(run_id)},
                )
                conn.execute(text("DELETE FROM payroll_runs WHERE id = :rid"), {"rid": run_id})
            if journal_id is not None:
                conn.execute(
                    text("DELETE FROM journal_entries WHERE id = :jid"), {"jid": journal_id}
                )


def test_async_jobs_commerce_gateway_import_export_and_optional_guards() -> None:
    """AsyncJobs imports products and exports orders strictly via commerce.public + ORM."""
    ctx = _kuro_ctx()
    repo = SqlAlchemyAsyncJobsRepository()
    job_id = uuid4()
    sku = f"W4CSV-{uuid4().hex[:6].upper()}"

    try:
        count_before = async_jobs_public.count_async_jobs(ctx)
        repo.create_import_job(
            ctx,
            job_id=job_id,
            cloud_provider="local",
            storage_bucket="uploads",
            storage_key=f"kuro-group/imports/{job_id}.csv",
            message_id=f"msg-{job_id.hex[:8]}",
            actor_email="owner@kuro.dev",
        )
        assert async_jobs_public.count_async_jobs(ctx) == count_before + 1

        summary = repo.import_products_and_complete_job(
            ctx,
            job_id=job_id,
            rows=[
                {
                    "sku": sku,
                    "name": "Wave4 Imported Item",
                    "description": "Imported via commerce.public",
                    "price_cents": 4500,
                    "stock_qty": 9,
                }
            ],
            actor_email="owner@kuro.dev",
        )
        assert summary == {"imported_rows": 1}

        with company_session(ctx) as conn:
            db = orm_session(conn)
            job = db.scalar(select(AsyncJobModel).where(AsyncJobModel.id == job_id))
            assert job is not None
            assert job.status == JobStatus.COMPLETED.value
            assert job.summary_json == {"imported_rows": 1}

            prod = db.scalar(select(ProductModel).where(ProductModel.sku == sku))
            assert prod is not None
            assert prod.name == "Wave4 Imported Item"
            assert int(prod.price_cents) == 4500
            assert int(prod.stock_qty) == 9

        exported = repo.list_orders_for_export(ctx)
        assert isinstance(exported, list)

        # Optional table guards on starter tenant without inventory/commerce/async_jobs
        with _ephemeral_starter_company() as starter_ctx:
            assert async_jobs_public.count_async_jobs(starter_ctx) == 0
            assert inventory_public.get_branch_stock_map(starter_ctx, product_ids=[uuid4()]) == {}
            assert inventory_public.list_product_branch_stocks(starter_ctx, product_id=uuid4()) == (
                []
            )
            assert commerce_public.get_product_by_id(starter_ctx, uuid4()) is None
            assert commerce_public.get_products_by_ids(starter_ctx, [uuid4()]) == {}
            assert commerce_public.list_active_products_brief(starter_ctx) == []
            assert commerce_public.export_orders_rows(starter_ctx) == []
            assert commerce_public.search_product_ids(starter_ctx, q="anything") == []
            assert commerce_public.bulk_upsert_products_from_csv(
                starter_ctx,
                rows=[
                    {
                        "sku": "NO-TBL-1",
                        "name": "No Table Item",
                        "description": "",
                        "price_cents": 100,
                        "stock_qty": 1,
                    }
                ],
                actor_email="owner@example.test",
            ) == {"imported_rows": 0}
    finally:
        with company_session(ctx) as conn:
            conn.execute(text("DELETE FROM products WHERE sku = :sku"), {"sku": sku})
            conn.execute(text("DELETE FROM async_jobs WHERE id = :jid"), {"jid": job_id})


def test_update_product_preserves_stock_when_branch_inventory_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Updating stock_qty must NOT wipe products.stock_qty to 0 if branch_inventory is absent."""
    ctx = _kuro_ctx()
    branches = branches_public.list_active_branches(ctx)
    branch_id = str(branches[0]["id"])
    catalog = SqlAlchemyCatalogRepository()

    sku = f"W4NOINV-{uuid4().hex[:6].upper()}"
    created = catalog.create_product(
        ctx,
        {
            "sku": sku,
            "name": "Wave4 No-Inventory Preserve Probe",
            "branch_id": branch_id,
            "price_cents": 1990,
            "stock_qty": 5,
        },
    )
    product_id = UUID(created["id"])

    try:
        # Simulate absent/unprovisioned branch_inventory (ensure_initial_stock no-ops, map is {})
        with monkeypatch.context() as mp:
            mp.setattr(inventory_public, "ensure_initial_stock", lambda *_a, **_kw: None)
            mp.setattr(inventory_public, "get_branch_stock_map", lambda *_a, **_kw: {})
            updated = catalog.update_product(
                ctx,
                product_id,
                {"stock_qty": 42, "version_lock": 1},
            )
            assert updated["stock_qty"] == 42

        persisted = commerce_public.get_product_by_id(ctx, product_id)
        assert persisted is not None
        assert persisted["stock_qty"] == 42
    finally:
        with company_session(ctx) as conn:
            conn.execute(text("DELETE FROM products WHERE id = :pid"), {"pid": product_id})


def test_list_inventory_paginated_sql_filtering_and_paging() -> None:
    """list_inventory_paginated executes SQL COUNT/LIMIT/OFFSET and q filtering via gateways."""
    ctx = _kuro_ctx()
    branches = branches_public.list_active_branches(ctx)
    assert len(branches) >= 2
    branch_a = branches[0]
    branch_b = branches[1]
    branch_a_id = str(branch_a["id"])
    branch_b_id = str(branch_b["id"])

    catalog = SqlAlchemyCatalogRepository()
    inv = SqlAlchemyInventoryRepository()
    tag = uuid4().hex[:6].upper()
    sku = f"W4PG-{tag}"
    prod_name = f"Paginated Widget {tag}"
    created = catalog.create_product(
        ctx,
        {
            "sku": sku,
            "name": prod_name,
            "branch_id": branch_a_id,
            "price_cents": 2500,
            "stock_qty": 10,
        },
    )
    product_id = str(created["id"])

    try:
        inv.upsert_stock(ctx, branch_b_id, product_id, 6)

        # 1. Paginate without q (filtered by product_id -> 2 rows across 2 pages of size 1)
        page1, total1 = inv.list_inventory_paginated(
            ctx, product_id=product_id, page=1, page_size=1
        )
        page2, total2 = inv.list_inventory_paginated(
            ctx, product_id=product_id, page=2, page_size=1
        )
        assert total1 == 2 and total2 == 2
        assert len(page1) == 1 and len(page2) == 1
        assert page1[0]["id"] != page2[0]["id"]
        assert {page1[0]["branch_id"], page2[0]["branch_id"]} == {branch_a_id, branch_b_id}

        # 2. q matching SKU (case-insensitive)
        by_sku, sku_total = inv.list_inventory_paginated(ctx, q=sku.lower(), page=1, page_size=10)
        assert sku_total == 2
        assert len(by_sku) == 2
        assert all(r["sku"] == sku for r in by_sku)

        # 3. q matching product name
        by_name, name_total = inv.list_inventory_paginated(
            ctx, q=f"widget {tag.lower()}", page=1, page_size=10
        )
        assert name_total == 2
        assert len(by_name) == 2

        # 4. q matching branch name (scoped to our product_id)
        by_branch, br_total = inv.list_inventory_paginated(
            ctx,
            product_id=product_id,
            q=str(branch_b["name"]),
            page=1,
            page_size=10,
        )
        assert br_total == 1
        assert len(by_branch) == 1
        assert by_branch[0]["branch_id"] == branch_b_id

        # 5. Non-matching q short-circuits cleanly to ([], 0)
        empty, empty_total = inv.list_inventory_paginated(
            ctx, q=f"nonexistent-{uuid4().hex}", page=1, page_size=10
        )
        assert empty == [] and empty_total == 0
    finally:
        with company_session(ctx) as conn:
            conn.execute(text("DELETE FROM products WHERE id = :pid"), {"pid": UUID(product_id)})


def test_arch_rules_for_all_business_modules_wave4(tmp_path: Path) -> None:
    """ARCH901/ARCH904/ARCH905 enforce strict isolation on ALL app/modules/** files."""
    # 1. Raw text() in ANY business module repository triggers ARCH904
    for rel in (
        "app/modules/accounting/infrastructure/repository.py",
        "app/modules/blog/infrastructure/repository.py",
        "app/modules/lookup/infrastructure/repository.py",
        "app/modules/hrm/infrastructure/repository.py",
        "app/modules/inventory/infrastructure/repository.py",
        "app/modules/commerce/infrastructure/catalog_repository.py",
        "app/modules/commerce/infrastructure/order_repository.py",
        "app/modules/commerce/infrastructure/repository.py",
        "app/modules/async_jobs/infrastructure/repository.py",
    ):
        path = _write(
            tmp_path,
            rel,
            (
                "from sqlalchemy import text\n"
                "def bad(conn):\n"
                "    return conn.execute(text('SELECT 1'))\n"
            ),
        )
        assert classify_file(rel) == "infrastructure_repository"
        assert "ARCH904" in _rules(scan_file(path, rel))

    # 2. Cross-module internal imports inside app/modules/** trigger ARCH901
    for rel, bad_import in (
        (
            "app/modules/commerce/infrastructure/order_repository.py",
            (
                "from app.modules.inventory.infrastructure.repository import (\n"
                "    SqlAlchemyInventoryRepository,\n"
                ")\n"
            ),
        ),
        (
            "app/modules/inventory/infrastructure/repository.py",
            "from app.modules.commerce.infrastructure.models import ProductModel\n",
        ),
        (
            "app/modules/hrm/infrastructure/repository.py",
            (
                "from app.modules.accounting.infrastructure.repository import (\n"
                "    SqlAlchemyAccountingRepository,\n"
                ")\n"
            ),
        ),
        (
            "app/modules/blog/application/service.py",
            (
                "from app.organization.workspace.infrastructure.repository import (\n"
                "    SqlAlchemyWorkspaceRepository,\n"
                ")\n"
            ),
        ),
        (
            "app/modules/async_jobs/infrastructure/repository.py",
            (
                "from app.modules.commerce.infrastructure.catalog_repository import (\n"
                "    SqlAlchemyCatalogRepository,\n"
                ")\n"
            ),
        ),
    ):
        path = _write(tmp_path, rel, bad_import)
        assert "ARCH901" in _rules(scan_file(path, rel)), f"Expected ARCH901 for {rel}"

    # 3. Exporting ORM models in any business module public.py triggers ARCH905
    for rel, bad_import in (
        (
            "app/modules/inventory/public.py",
            "from app.modules.inventory.infrastructure.models import BranchInventoryModel\n",
        ),
        (
            "app/modules/commerce/public.py",
            "from app.modules.commerce.infrastructure.models import ProductModel\n",
        ),
        (
            "app/modules/async_jobs/public.py",
            "from app.modules.async_jobs.infrastructure.models import AsyncJobModel\n",
        ),
        (
            "app/modules/accounting/public.py",
            "from app.modules.accounting.infrastructure.models import JournalEntryModel\n",
        ),
    ):
        path = _write(tmp_path, rel, bad_import)
        assert classify_file(rel) == "module_public_gateway"
        assert "ARCH905" in _rules(scan_file(path, rel)), f"Expected ARCH905 for {rel}"
