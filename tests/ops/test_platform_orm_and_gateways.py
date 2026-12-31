from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from scripts.check_architecture import Violation, classify_file, scan_file
from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.modules.accounting import public as accounting_public
from app.modules.commerce import public as commerce_public
from app.modules.lookup import public as lookup_public
from app.organization.branches import public as branches_public
from app.organization.workspace import public as workspace_public
from app.platform.application.service import PlatformApplicationService
from app.platform.billing import public as billing_public
from app.platform.billing.infrastructure.models import MonthlyCommissionInvoiceModel
from app.platform.companies import public as companies_public
from app.platform.companies.infrastructure.models import CompanySubscriptionModel
from app.platform.payments import public as payments_public
from app.platform.plans import public as plans_public
from app.platform.support import public as support_public
from app.platform.support.infrastructure.models import (
    SupportTicketMessageModel,
    SupportTicketModel,
)
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext, MembershipClaim
from app.shared_kernel.infrastructure.db.company_ddl import drop_company_schema
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    control_session,
    owner_company_read_session,
    owner_transaction,
)


def _write(root: Path, rel_path: str, content: str) -> Path:
    file_path = root / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    return file_path


def _rules(violations: list[Violation]) -> set[str]:
    return {v.rule for v in violations}


@contextmanager
def _ephemeral_no_commerce_company(plan_code: str = "starter") -> Iterator[CompanyContext]:
    slug = f"w2nc-{uuid4().hex[:8]}"
    owner_email = f"owner-{slug}@example.test"
    ctx = companies_public.create_company_with_schema(
        slug=slug,
        name=f"Wave2 No-Commerce {slug}",
        industry="services",
        owner_email=owner_email,
        plan_code=plan_code,
    )
    workspace_public.ensure_default_workspace_config(
        ctx,
        brand_name=ctx.name,
        tagline="Wave 2 test workspace",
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


def test_owner_billing_without_commerce_tables_returns_clean_zero_sales() -> None:
    """Tenant without commerce module (no orders/order_refunds tables) returns zero sales."""
    with _ephemeral_no_commerce_company(plan_code="starter") as ctx:
        now = datetime.now(UTC)
        period_start = now - timedelta(days=30)

        # Direct commerce gateway aggregation inside owner_company_read_session returns zero totals
        with owner_company_read_session(ctx) as ro_conn:
            agg = commerce_public.aggregate_orders_for_billing(
                ctx,
                period_start=period_start,
                period_end=now,
                conn=ro_conn,
            )
        assert agg == {
            "gross_sales_cents": 0,
            "refunds_cents": 0,
            "net_sales_cents": 0,
            "by_branch": [],
        }

        # Trigger due anniversary billing sweep on this no-commerce tenant
        due_time = now - timedelta(hours=2)
        with owner_transaction() as conn:
            orm_session(conn).execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .values(next_billing_at=due_time)
            )

        issued = billing_public.run_anniversary_billing_sweep(as_of=now)
        matching = [inv for inv in issued if inv["company_id"] == str(ctx.company_id)]
        assert len(matching) == 1
        inv = matching[0]
        assert inv["invoice_type"] == "anniversary"
        assert inv["gross_sales_cents"] == 0
        assert inv["refunds_cents"] == 0
        assert inv["net_sales_cents"] == 0
        assert inv["commission_due_cents"] == 0
        assert inv["plan_fee_cents"] > 0
        assert inv["total_due_cents"] == inv["plan_fee_cents"]
        assert inv["branch_breakdown"] == []


def test_monthly_commission_invoice_upsert_preserves_anniversary_vs_commission_separation() -> None:
    """Commission vs anniversary invoice upserts for the same month stay isolated."""
    with _ephemeral_no_commerce_company(plan_code="growth") as ctx:
        now = datetime.now(UTC)
        billing_month = now.strftime("%Y-%m")

        # 1. Generate commission invoice via billing.public (twice -> idempotent upsert)
        comm_inv_1 = billing_public.generate_monthly_invoice(
            ctx.company_id, ctx.slug, billing_month
        )
        comm_inv_2 = billing_public.generate_monthly_invoice(
            ctx.company_id, ctx.slug, billing_month
        )
        assert comm_inv_1["id"] == comm_inv_2["id"]
        assert comm_inv_1["invoice_number"] == comm_inv_2["invoice_number"]
        assert comm_inv_2["invoice_type"] == "commission"

        # 2. Run anniversary billing sweep for the SAME billing_month -> separate row
        with owner_transaction() as conn:
            orm_session(conn).execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .values(next_billing_at=now - timedelta(minutes=10))
            )
        ann_invoices = billing_public.run_anniversary_billing_sweep(as_of=now)
        ann_inv = next(i for i in ann_invoices if i["company_id"] == str(ctx.company_id))
        assert ann_inv["invoice_type"] == "anniversary"
        assert ann_inv["id"] != comm_inv_2["id"]

        # Re-running anniversary sweep updates the anniversary row without clobbering commission
        with owner_transaction() as conn:
            orm_session(conn).execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .values(next_billing_at=now - timedelta(minutes=5))
            )
        ann_invoices_2 = billing_public.run_anniversary_billing_sweep(as_of=now)
        ann_inv_2 = next(i for i in ann_invoices_2 if i["company_id"] == str(ctx.company_id))
        assert ann_inv_2["id"] == ann_inv["id"]
        assert ann_inv_2["invoice_number"] == ann_inv["invoice_number"]

        # 3. Race-safe paid invoice protection: paid rows MUST NEVER be overwritten by upsert
        sentinel_due = (now - timedelta(days=15)).date()
        sentinel_total = 77777
        with owner_transaction() as conn:
            orm_session(conn).execute(
                update(MonthlyCommissionInvoiceModel)
                .where(
                    MonthlyCommissionInvoiceModel.id.in_(
                        [UUID(comm_inv_2["id"]), UUID(ann_inv_2["id"])]
                    )
                )
                .values(
                    status="paid",
                    due_date=sentinel_due,
                    total_due_cents=sentinel_total,
                    paid_at=now,
                )
            )
            # Direct PostgreSQL ON CONFLICT DO UPDATE WHERE status <> 'paid' skips paid row
            race_stmt = pg_insert(MonthlyCommissionInvoiceModel).values(
                id=uuid4(),
                invoice_number=f"INV-RACE-{uuid4().hex[:6]}",
                company_id=ctx.company_id,
                billing_month=billing_month,
                invoice_type="anniversary",
                due_date=now.date(),
                total_due_cents=999999,
                status="issued",
            )
            race_res = orm_session(conn).scalar(
                race_stmt.on_conflict_do_update(
                    index_elements=[
                        MonthlyCommissionInvoiceModel.company_id,
                        MonthlyCommissionInvoiceModel.billing_month,
                        MonthlyCommissionInvoiceModel.invoice_type,
                    ],
                    set_={
                        "due_date": race_stmt.excluded.due_date,
                        "total_due_cents": race_stmt.excluded.total_due_cents,
                    },
                    where=(MonthlyCommissionInvoiceModel.status != "paid"),
                ).returning(MonthlyCommissionInvoiceModel.id)
            )
            assert race_res is None

            orm_session(conn).execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .values(next_billing_at=now - timedelta(minutes=2))
            )

        with pytest.raises(ValidationError, match="already paid"):
            billing_public.generate_monthly_invoice(ctx.company_id, ctx.slug, billing_month)

        ann_paid_sweep = billing_public.run_anniversary_billing_sweep(as_of=now)
        ann_paid = next(i for i in ann_paid_sweep if i["company_id"] == str(ctx.company_id))
        assert ann_paid["status"] == "paid"
        assert ann_paid["total_due_cents"] == sentinel_total
        assert ann_paid["due_date"] == sentinel_due.isoformat()

        with control_session() as conn:
            rows = (
                orm_session(conn)
                .scalars(
                    select(MonthlyCommissionInvoiceModel).where(
                        MonthlyCommissionInvoiceModel.company_id == ctx.company_id,
                        MonthlyCommissionInvoiceModel.billing_month == billing_month,
                    )
                )
                .all()
            )
        assert {r.invoice_type for r in rows} == {"commission", "anniversary"}
        assert len(rows) == 2
        for r in rows:
            assert r.status == "paid"
            assert int(r.total_due_cents) == sentinel_total
            assert r.due_date == sentinel_due


def test_platform_public_gateways_batch_enrichment_and_support_lifecycle() -> None:
    """Verify plans, companies, billing, payments, support, and bridge public gateways."""
    # Plans gateway
    plans = plans_public.list_plans()
    assert len(plans) >= 3
    starter = plans_public.get_plan("starter")
    assert starter is not None
    assert starter["code"] == "starter"
    catalog_map = plans_public.get_module_catalog_map()
    assert "commerce" in catalog_map
    assert "blog" in catalog_map
    assert plans_public.calculate_discounted_module_price(4900, 15, False) == 4165
    assert plans_public.calculate_discounted_module_price(4900, 15, True) == 0

    # Companies gateway + aggregate counters
    ctx = companies_public.get_company_by_slug("kuro-group")
    assert ctx is not None
    by_id = companies_public.get_company_by_id(ctx.company_id)
    assert by_id is not None and by_id["slug"] == "kuro-group"
    batch_companies = companies_public.get_companies_by_ids([ctx.company_id])
    assert ctx.company_id in batch_companies

    plan_counts = companies_public.count_subscriptions_by_plan()
    assert sum(plan_counts.values()) >= 2
    mod_counts = companies_public.count_active_module_subscriptions_map()
    assert mod_counts.get("blog", 0) >= 1

    snapshot = companies_public.get_subscription_snapshot(ctx.company_id)
    assert snapshot["plan_code"] == ctx.plan_code
    assert isinstance(snapshot["active_modules"], list)

    # Support gateway lifecycle (create -> list -> detail -> append message -> count -> cleanup)
    from app.organization.identity import public as identity_public

    owner = identity_public.get_user_by_email("owner@kuro.dev")
    assert owner is not None
    principal = AuthPrincipal(
        user_id=UUID(owner["id"]),
        email=str(owner["email"]),
        full_name=str(owner["full_name"]),
        is_platform_admin=False,
        memberships={ctx.slug: MembershipClaim(role=Role.COMPANY_OWNER, branch_id=None)},
    )
    created_ticket_id: UUID | None = None
    try:
        open_before = support_public.count_open_tickets(company_id=ctx.company_id)
        ticket = support_public.create_company_ticket(
            ctx,
            principal=principal,
            subject=f"Wave2 Gateway Test {uuid4().hex[:6]}",
            description="Initial gateway test description",
            category="investigation",
            priority="medium",
            module_code="general",
        )
        created_ticket_id = UUID(ticket["id"])
        assert ticket["status"] == "new"

        tickets_page, total = support_public.list_company_tickets(ctx.company_id)
        assert total >= 1
        assert any(t["id"] == ticket["id"] for t in tickets_page)

        open_after = support_public.count_open_tickets(company_id=ctx.company_id)
        assert open_after == open_before + 1

        # Fail-closed tenant scoping: non-platform realm without company_id must fail closed
        with pytest.raises(ValidationError, match="company_id is required"):
            support_public.append_ticket_message(
                created_ticket_id,
                principal=principal,
                body="Must be rejected without company_id",
                sender_realm="tenant",
                company_id=None,
            )

        from app.platform.support.infrastructure.repository import (
            SqlAlchemyPlatformSupportRepository,
        )

        with pytest.raises(ValidationError, match="company_id is required"):
            SqlAlchemyPlatformSupportRepository().append_ticket_message(
                created_ticket_id,
                principal=principal,
                body="Must also be rejected at repository layer",
                sender_realm="tenant",
                company_id=None,
            )

        _, reply_msg = support_public.append_ticket_message(
            created_ticket_id,
            principal=principal,
            body="Follow-up via support.public",
            sender_realm="tenant",
            company_id=ctx.company_id,
        )
        assert reply_msg["body"] == "Follow-up via support.public"

        detail = support_public.get_company_ticket_detail(ctx.company_id, created_ticket_id)
        assert detail["ticket"]["id"] == ticket["id"]
        assert len(detail["messages"]) == 2
    finally:
        if created_ticket_id is not None:
            with control_session() as conn:
                conn.execute(
                    delete(SupportTicketMessageModel).where(
                        SupportTicketMessageModel.ticket_id == created_ticket_id
                    )
                )
                conn.execute(
                    delete(SupportTicketModel).where(SupportTicketModel.id == created_ticket_id)
                )

    # Confirm bridge gateways expose expected callables
    assert callable(accounting_public.ensure_default_chart_of_accounts)
    assert callable(accounting_public.post_order_payment_journal)
    assert callable(accounting_public.post_order_refund_journal)
    assert callable(accounting_public.post_lookup_fee_journal)
    assert callable(commerce_public.mark_order_paid_from_webhook)
    assert callable(commerce_public.aggregate_orders_for_billing)
    assert callable(lookup_public.unlock_lookup_order_from_webhook)
    assert callable(payments_public.record_payment_ledger_entry)
    assert callable(payments_public.process_unified_webhook)


def test_wave2_architecture_rules_platform_strict_isolation(tmp_path: Path) -> None:
    """Negative AST tests for Wave 2: ARCH901, ARCH903, ARCH904, ARCH905 on app/platform/**."""
    # Classify new Wave 2 public gateways & ORM models
    for rel in (
        "app/platform/plans/public.py",
        "app/platform/companies/public.py",
        "app/platform/billing/public.py",
        "app/platform/payments/public.py",
        "app/platform/support/public.py",
        "app/organization/workspace/public.py",
        "app/modules/accounting/public.py",
        "app/modules/commerce/public.py",
        "app/modules/lookup/public.py",
    ):
        assert classify_file(rel) == "module_public_gateway"

    # ARCH903: platform/application/service.py MUST NOT import app.bootstrap.*
    svc_rel = "app/platform/application/service.py"
    bad_boot = _write(
        tmp_path,
        svc_rel,
        "from app.bootstrap.seed import initialize_company_workspace\n",
    )
    assert "ARCH903" in _rules(scan_file(bad_boot, svc_rel))

    # ARCH901: platform root facade (application/service.py) must NOT import sub-context internals
    for bad_import in (
        "from app.platform.companies.infrastructure.repository import (\n"
        "    SqlAlchemyCompanyRepository,\n"
        ")\n",
        "from app.platform.billing.infrastructure.repository import SqlAlchemyBillingRepository\n",
        "from app.platform.plans.infrastructure.models import PlanModel\n",
        "from app.platform.payments.application.use_cases import UnifiedPaymentWebhookUseCase\n",
    ):
        path = _write(tmp_path, svc_rel, bad_import)
        assert "ARCH901" in _rules(scan_file(path, svc_rel)), (
            f"Expected ARCH901 for platform facade import:\n{bad_import}"
        )

    # Good platform root facade imports (public gateways + sibling presentation/application layers)
    good_router_rel = "app/platform/presentation/platform_admin_router.py"
    good_router = _write(
        tmp_path,
        good_router_rel,
        (
            "from app.platform.application.service import PlatformApplicationService\n"
            "from app.platform.presentation.schemas import PlanUpdateRequest\n"
        ),
    )
    assert scan_file(good_router, good_router_rel) == []

    # ARCH901: platform sub-contexts must NOT import each other's internals
    billing_repo_rel = "app/platform/billing/infrastructure/repository.py"
    bad_sub = _write(
        tmp_path,
        billing_repo_rel,
        "from app.platform.companies.infrastructure.models import CompanyModel\n",
    )
    assert "ARCH901" in _rules(scan_file(bad_sub, billing_repo_rel))

    # ARCH904: ALL 7 platform repositories forbid sqlalchemy.text(...)
    for rel in (
        "app/platform/plans/infrastructure/repository.py",
        "app/platform/companies/infrastructure/repository.py",
        "app/platform/billing/infrastructure/repository.py",
        "app/platform/billing/infrastructure/owner_billing_repository.py",
        "app/platform/billing/infrastructure/owner_retention_repository.py",
        "app/platform/payments/infrastructure/repository.py",
        "app/platform/support/infrastructure/repository.py",
    ):
        path = _write(
            tmp_path,
            rel,
            "from sqlalchemy import text\ndef bad() -> object:\n    return text('SELECT 1')\n",
        )
        assert "ARCH904" in _rules(scan_file(path, rel)), f"Expected ARCH904 for {rel}"

    # ARCH905: Wave 2 public.py gateways forbid ORM model exports and sqlalchemy.text
    billing_pub_rel = "app/platform/billing/public.py"
    for snippet in (
        "from app.platform.billing.infrastructure.models import MonthlyCommissionInvoiceModel\n",
        "from sqlalchemy import text\n",
        "from fastapi import APIRouter\n",
    ):
        path = _write(tmp_path, billing_pub_rel, snippet)
        assert "ARCH905" in _rules(scan_file(path, billing_pub_rel)), (
            f"Expected ARCH905 for Wave 2 public gateway:\n{snippet}"
        )


def test_platform_service_provision_company_uses_public_gateways_only() -> None:
    """PlatformApplicationService.provision_company initializes branch & workspace without seed."""
    slug = f"w2prov-{uuid4().hex[:8]}"
    owner_email = f"owner-{slug}@example.test"
    company_id: UUID | None = None
    schema_name: str | None = None
    try:
        res = PlatformApplicationService().provision_company(
            slug=slug,
            name=f"Wave2 Provisioned {slug}",
            industry="retail",
            owner_email=owner_email,
            plan_code="starter",
        )
        company_id = UUID(res["id"])
        schema_name = str(res["schema_name"])
        assert res["slug"] == slug
        assert res["version_lock"] == 1
        assert "blog" in res["enabled_modules"]

        ctx = companies_public.get_company_by_slug(slug)
        assert ctx is not None
        assert branches_public.count_branches(ctx) >= 1
        ws = workspace_public.ensure_default_workspace_config(ctx, brand_name=ctx.name)
        assert ws["brand_name"] == ctx.name
        assert "en" in ws["translations"] and "vi" in ws["translations"]
        assert ws["translations"]["en"]["brand_name"] == ctx.name
    finally:
        if schema_name is not None:
            with owner_transaction() as conn:
                drop_company_schema(conn, schema_name)
        if company_id is not None and schema_name is not None:
            with admin_transaction() as conn:
                conn.execute(
                    text(
                        "DELETE FROM public.schema_migration_history WHERE target_schema = :schema"
                    ),
                    {"schema": schema_name},
                )
                conn.execute(
                    text("DELETE FROM public.companies WHERE id = :cid"),
                    {"cid": company_id},
                )
