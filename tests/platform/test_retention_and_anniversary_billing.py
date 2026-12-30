from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.bootstrap.seed import initialize_company_workspace
from app.platform.billing.application.anniversary_billing_cli import (
    run_anniversary_billing_cycle,
)
from app.platform.billing.application.retention_worker_cli import run_retention_sweep_cycle
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import DB_OWNER_ROLE, Role
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.company_ddl import drop_company_schema
from app.shared_kernel.infrastructure.db.migrations import get_migration_status
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    company_session,
    control_session,
    owner_advisory_lock,
    owner_transaction,
)
from app.shared_kernel.infrastructure.security.jwt_service import hash_password
from tests.conftest import login_as


class _CapturingMail:
    def __init__(self, *, delivered: bool = True) -> None:
        self.delivered = delivered
        self.sent: list[dict[str, Any]] = []

    def send_email(
        self,
        to_email: str,
        subject: str,
        body_text: str,
        html_body: str | None = None,
    ) -> dict[str, Any]:
        entry = {
            "to": to_email,
            "subject": subject,
            "body_text": body_text,
            "html_body": html_body,
        }
        self.sent.append(entry)
        return {"delivered": self.delivered, "to": to_email, "subject": subject}


@contextmanager
def _ephemeral_company(
    plan_code: str = "growth",
) -> Iterator[tuple[CompanyContext, str, str]]:
    slug = f"ret-{uuid4().hex[:8]}"
    owner_email = f"owner-{slug}@example.test"
    password = "TestPassword123!"
    repo = SqlAlchemyCompanyRepository()
    ctx = repo.create_company_with_schema(
        slug=slug,
        name=f"Retention Co {slug}",
        industry="retail",
        owner_email=owner_email,
        plan_code=plan_code,
    )
    initialize_company_workspace(ctx)

    user_id = uuid4()
    with admin_transaction() as conn:
        conn.execute(
            text(
                "INSERT INTO public.users (id, email, full_name, password_hash, is_platform_admin) "
                "VALUES (:id, :email, :name, :pw, FALSE)"
            ),
            {
                "id": user_id,
                "email": owner_email,
                "name": f"Owner {slug}",
                "pw": hash_password(password),
            },
        )
        conn.execute(
            text(
                "INSERT INTO public.company_memberships (id, user_id, company_id, role) "
                "VALUES (:id, :uid, :cid, :role)"
            ),
            {
                "id": uuid4(),
                "uid": user_id,
                "cid": ctx.company_id,
                "role": Role.COMPANY_OWNER.value,
            },
        )
    try:
        yield ctx, owner_email, password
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
            conn.execute(
                text("DELETE FROM public.users WHERE id = :uid"),
                {"uid": user_id},
            )


def _schema_tables(schema_name: str) -> set[str]:
    with control_session() as conn:
        rows = conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = :schema"),
            {"schema": schema_name},
        ).all()
    return {str(r[0]) for r in rows}


def test_module_retention_countdown_warning_email_restore_and_purge(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="growth") as (ctx, owner_email, password):
        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        # 1. Subscribe HRM and create an employee row
        assert (
            client.post("/api/admin/billing/modules/hrm/subscribe", headers=headers).status_code
            == 200
        )
        emp = client.post(
            "/api/admin/hrm/employees",
            headers=headers,
            json={
                "employee_code": "RET-01",
                "full_name": "Retention Employee",
                "email": "ret-emp@example.test",
                "department": "Engineering",
                "job_title": "Engineer",
                "monthly_salary_cents": 300000,
            },
        )
        assert emp.status_code == 201, emp.text

        # 2. Cancel HRM -> pending_deletion with 30-day countdown, data preserved, API 402
        cancel_resp = client.post("/api/admin/billing/modules/hrm/cancel", headers=headers)
        assert cancel_resp.status_code == 200, cancel_resp.text
        cancel_body = cancel_resp.json()
        assert cancel_body["status"] == "pending_deletion"
        assert cancel_body["days_remaining"] == 30
        assert cancel_body["purge_after"] is not None

        assert "employees" in _schema_tables(ctx.schema_name)
        assert client.get("/api/admin/hrm/employees", headers=headers).status_code == 402

        # Exposed in both /api/admin/dashboard and /api/admin/billing
        dash = client.get("/api/admin/dashboard", headers=headers).json()
        assert any(
            n["scope"] == "module" and n["target_code"] == "hrm" for n in dash["retention_notices"]
        )
        bill = client.get("/api/admin/billing", headers=headers).json()
        assert any(
            n["scope"] == "module" and n["target_code"] == "hrm" for n in bill["retention_notices"]
        )

        # 3. Retention sweep at day 20 (10 days left) -> 0 warning emails
        cancelled_at = datetime.fromisoformat(cancel_body["cancelled_at"])
        mail = _CapturingMail()
        sweep_d20 = run_retention_sweep_cycle(
            as_of=cancelled_at + timedelta(days=20),
            mail=mail,
        )
        assert sweep_d20["warnings_sent_count"] == 0
        assert len(mail.sent) == 0

        # 4. Retention sweep at day 24 (6 days left) -> 1 warning email!
        sweep_d24 = run_retention_sweep_cycle(
            as_of=cancelled_at + timedelta(days=24),
            mail=mail,
        )
        assert sweep_d24["warnings_sent_count"] == 1
        assert len(mail.sent) == 1
        assert mail.sent[0]["to"] == owner_email
        assert (
            "hrm" in mail.sent[0]["subject"].lower() or "payroll" in mail.sent[0]["subject"].lower()
        )

        # 5. Sweep again at day 25 -> 0 duplicate warning emails!
        sweep_d25 = run_retention_sweep_cycle(
            as_of=cancelled_at + timedelta(days=25),
            mail=mail,
        )
        assert sweep_d25["warnings_sent_count"] == 0
        assert len(mail.sent) == 1

        # 6. Restore before expiry -> clears countdown & 100% of data intact!
        restore_resp = client.post("/api/admin/billing/modules/hrm/restore", headers=headers)
        assert restore_resp.status_code == 200, restore_resp.text
        assert restore_resp.json()["status"] == "active"

        emps_after = client.get("/api/admin/hrm/employees", headers=headers)
        assert emps_after.status_code == 200, emps_after.text
        assert any(e["employee_code"] == "RET-01" for e in emps_after.json())

        # 7. Cancel again and run sweep past purge_after -> drops HRM tables via msb_owner!
        cancel2 = client.post("/api/admin/billing/modules/hrm/cancel", headers=headers).json()
        purge_dt = datetime.fromisoformat(cancel2["purge_after"]) + timedelta(minutes=5)
        mail2 = _CapturingMail()
        sweep_purge = run_retention_sweep_cycle(as_of=purge_dt, mail=mail2)
        assert sweep_purge["executed_by_role"] == DB_OWNER_ROLE
        assert any(
            p["company_slug"] == ctx.slug and p["module_code"] == "hrm"
            for p in sweep_purge["modules_purged"]
        )
        tables_after_purge = _schema_tables(ctx.schema_name)
        assert "employees" not in tables_after_purge
        assert "payroll_runs" not in tables_after_purge

        bill_after = client.get("/api/admin/billing", headers=headers).json()
        cat_after = {m["code"]: m for m in bill_after["module_catalog"]}
        assert cat_after["hrm"]["status"] == "purged"


def test_anniversary_billing_month_end_clamping_non_commerce_and_commerce_tenants(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200

    # Part A: Non-commerce tenant registered on Jan 31 -> bills Feb 28 ($0 GMV), advances to Mar 31
    with _ephemeral_company(plan_code="starter") as (ctx_nc, owner_nc, _pw_nc):
        jan_31 = datetime(2026, 1, 31, 10, 0, tzinfo=UTC)
        feb_28 = datetime(2026, 2, 28, 10, 0, tzinfo=UTC)
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET registered_at = :reg, billing_anchor_day = 31, next_billing_at = :nxt "
                    "WHERE company_id = :cid"
                ),
                {"reg": jan_31, "nxt": feb_28, "cid": ctx_nc.company_id},
            )

        mail_nc = _CapturingMail()
        invoices = run_anniversary_billing_cycle(
            as_of=feb_28 + timedelta(minutes=1),
            mail=mail_nc,
        )
        inv_nc = next((i for i in invoices if i["company_id"] == str(ctx_nc.company_id)), None)
        assert inv_nc is not None
        assert inv_nc["calculated_by_role"] == DB_OWNER_ROLE
        assert inv_nc["plan_fee_cents"] == 2900
        assert inv_nc["modules_fee_cents"] == 0  # only free blog active
        assert inv_nc["gross_sales_cents"] == 0
        assert inv_nc["commission_due_cents"] == 0
        assert inv_nc["total_due_cents"] == 2900
        assert any(m["to"] == owner_nc for m in mail_nc.sent)

        # Verify next_billing_at clamped back to Mar 31!
        with control_session() as conn:
            nxt_after = conn.execute(
                text(
                    "SELECT next_billing_at FROM public.company_subscriptions "
                    "WHERE company_id = :cid"
                ),
                {"cid": ctx_nc.company_id},
            ).scalar_one()
        assert nxt_after.year == 2026 and nxt_after.month == 3 and nxt_after.day == 31

    # Part B: Commerce tenant on Growth (15% off) with paid order & partial refund
    with _ephemeral_company(plan_code="growth") as (ctx_c, owner_c, pw_c):
        token = login_as(client, owner_c, pw_c)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx_c.slug}
        assert (
            client.post(
                "/api/admin/billing/modules/commerce/subscribe", headers=headers
            ).status_code
            == 200
        )

        # Refresh ctx so company_session sees commerce
        refreshed_ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug(ctx_c.slug)
        period_start = datetime(2026, 3, 15, 8, 0, tzinfo=UTC)
        period_end = datetime(2026, 4, 15, 8, 0, tzinfo=UTC)
        order_time = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)

        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET registered_at = :reg, billing_anchor_day = 15, next_billing_at = :nxt "
                    "WHERE company_id = :cid"
                ),
                {"reg": period_start, "nxt": period_end, "cid": ctx_c.company_id},
            )

        with company_session(refreshed_ctx) as conn:
            branch_id = conn.execute(
                text("SELECT id FROM branches ORDER BY is_headquarters DESC LIMIT 1")
            ).scalar_one()
            oid = uuid4()
            conn.execute(
                text(
                    "INSERT INTO orders (id, company_id, branch_id, order_number, "
                    "customer_email, customer_name, status, payment_status, total_cents, "
                    "commission_cents, refunded_cents, created_at) "
                    "VALUES (:id, :cid, :bid, :num, 'buyer@test.dev', 'Buyer', "
                    "'paid', 'partially_refunded', 50000, 500, 10000, :ts)"
                ),
                {
                    "id": oid,
                    "cid": ctx_c.company_id,
                    "bid": branch_id,
                    "num": f"ORD-ANN-{uuid4().hex[:6]}",
                    "ts": order_time,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO order_refunds (id, company_id, order_id, branch_id, "
                    "amount_cents, commission_reversal_cents, reason, created_at) "
                    "VALUES (:id, :cid, :oid, :bid, 10000, 100, 'Partial return', :ts)"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx_c.company_id,
                    "oid": oid,
                    "bid": branch_id,
                    "ts": order_time + timedelta(hours=1),
                },
            )

        mail_c = _CapturingMail()
        invoices_c = run_anniversary_billing_cycle(
            as_of=period_end + timedelta(minutes=1),
            mail=mail_c,
        )
        inv_c = next((i for i in invoices_c if i["company_id"] == str(ctx_c.company_id)), None)
        assert inv_c is not None
        assert inv_c["calculated_by_role"] == DB_OWNER_ROLE
        assert inv_c["plan_fee_cents"] == 9900
        assert inv_c["modules_fee_cents"] == 4165  # commerce 15% off $49
        assert inv_c["gross_sales_cents"] == 50000
        assert inv_c["refunds_cents"] == 10000
        assert inv_c["net_sales_cents"] == 40000
        assert inv_c["commission_due_cents"] == 400  # 1% of $400 net
        assert inv_c["total_due_cents"] == 9900 + 4165 + 400
        assert len(inv_c["branch_breakdown"]) == 1
        assert any(m["to"] == owner_c for m in mail_c.sent)


def test_plan_cancel_warning_restore_and_full_schema_purge(client: TestClient) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="starter") as (ctx, owner_email, password):
        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        cancel_resp = client.post("/api/admin/billing/plan/cancel", headers=headers)
        assert cancel_resp.status_code == 200, cancel_resp.text
        cancel_body = cancel_resp.json()
        assert cancel_body["status"] == "pending_deletion"
        assert cancel_body["days_remaining"] == 30

        # Visible in dashboard & billing retention notices
        bill = client.get("/api/admin/billing", headers=headers).json()
        assert bill["plan_status"] == "pending_deletion"
        assert bill["plan_days_remaining"] == 30
        assert any(n["scope"] == "plan" for n in bill["retention_notices"])

        # 7-day warning sent once
        cancelled_at = datetime.fromisoformat(cancel_body["cancelled_at"])
        mail = _CapturingMail()
        w1 = run_retention_sweep_cycle(as_of=cancelled_at + timedelta(days=24), mail=mail)
        assert w1["warnings_sent_count"] == 1
        assert len(mail.sent) == 1
        assert mail.sent[0]["to"] == owner_email

        w2 = run_retention_sweep_cycle(as_of=cancelled_at + timedelta(days=25), mail=mail)
        assert w2["warnings_sent_count"] == 0
        assert len(mail.sent) == 1

        # Restore plan clears countdown
        restore_resp = client.post("/api/admin/billing/plan/restore", headers=headers)
        assert restore_resp.status_code == 200, restore_resp.text
        assert restore_resp.json()["status"] == "active"
        assert client.get("/api/admin/billing", headers=headers).json()["plan_status"] == "active"

        # Cancel again and sweep past purge_after -> drops entire tenant schema via msb_owner
        cancel2 = client.post("/api/admin/billing/plan/cancel", headers=headers).json()
        purge_dt = datetime.fromisoformat(cancel2["purge_after"]) + timedelta(minutes=5)
        mail2 = _CapturingMail()
        purged = run_retention_sweep_cycle(as_of=purge_dt, mail=mail2)
        assert any(c["company_slug"] == ctx.slug for c in purged["companies_purged"])
        assert len(_schema_tables(ctx.schema_name)) == 0
        with control_session() as conn:
            comp_status = conn.execute(
                text("SELECT status FROM public.companies WHERE id = :cid"),
                {"cid": ctx.company_id},
            ).scalar_one()
        assert str(comp_status) == "purged"
        # Purged companies are excluded from list_companies() and get_migration_status()
        assert all(c["slug"] != ctx.slug for c in SqlAlchemyCompanyRepository().list_companies())
        assert all(s["company_slug"] != ctx.slug for s in get_migration_status()["schemas"])


def test_retention_warning_retries_when_mail_delivery_fails_or_omitted(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="growth") as (ctx, owner_email, password):
        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        assert (
            client.post("/api/admin/billing/modules/hrm/subscribe", headers=headers).status_code
            == 200
        )
        cancel_body = client.post("/api/admin/billing/modules/hrm/cancel", headers=headers).json()
        cancelled_at = datetime.fromisoformat(cancel_body["cancelled_at"])
        day24 = cancelled_at + timedelta(days=24)

        # 1. Sweep with mail=None -> warning NOT stamped, warnings_sent_count == 0
        res_none = run_retention_sweep_cycle(as_of=day24, mail=None)
        assert res_none["warnings_sent_count"] == 0
        with control_session() as conn:
            stamped_none = conn.execute(
                text(
                    "SELECT warning_email_sent_at FROM public.company_module_subscriptions "
                    "WHERE company_id = :cid AND module_code = 'hrm'"
                ),
                {"cid": ctx.company_id},
            ).scalar_one()
        assert stamped_none is None

        # 2. Sweep with failing mail adapter (delivered=False) -> warning NOT stamped
        failing_mail = _CapturingMail(delivered=False)
        res_fail = run_retention_sweep_cycle(as_of=day24, mail=failing_mail)
        assert res_fail["warnings_sent_count"] == 0
        assert len(failing_mail.sent) == 1
        with control_session() as conn:
            stamped_fail = conn.execute(
                text(
                    "SELECT warning_email_sent_at FROM public.company_module_subscriptions "
                    "WHERE company_id = :cid AND module_code = 'hrm'"
                ),
                {"cid": ctx.company_id},
            ).scalar_one()
        assert stamped_fail is None

        # 3. Subsequent sweep with working mail adapter -> delivers warning & stamps timestamp!
        working_mail = _CapturingMail(delivered=True)
        res_ok = run_retention_sweep_cycle(as_of=day24 + timedelta(hours=1), mail=working_mail)
        assert res_ok["warnings_sent_count"] == 1
        assert len(working_mail.sent) == 1
        assert working_mail.sent[0]["to"] == owner_email
        with control_session() as conn:
            stamped_ok = conn.execute(
                text(
                    "SELECT warning_email_sent_at FROM public.company_module_subscriptions "
                    "WHERE company_id = :cid AND module_code = 'hrm'"
                ),
                {"cid": ctx.company_id},
            ).scalar_one()
        assert stamped_ok is not None

        # 4. If plan itself is expiring in the same sweep, module warning is suppressed
        assert (
            client.post("/api/admin/billing/modules/lookup/subscribe", headers=headers).status_code
            == 200
        )
        client.post("/api/admin/billing/modules/lookup/cancel", headers=headers)
        client.post("/api/admin/billing/plan/cancel", headers=headers)
        # Set plan purge_after to now-1min (expiring), lookup purge_after to now+3days (in warn win)
        now = datetime.now(UTC)
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET purge_after = :exp_at WHERE company_id = :cid"
                ),
                {"exp_at": now - timedelta(minutes=1), "cid": ctx.company_id},
            )
            conn.execute(
                text(
                    "UPDATE public.company_module_subscriptions "
                    "SET purge_after = :warn_at, warning_email_sent_at = NULL "
                    "WHERE company_id = :cid AND module_code = 'lookup'"
                ),
                {"warn_at": now + timedelta(days=3), "cid": ctx.company_id},
            )
        mail_purge = _CapturingMail(delivered=True)
        res_exp = run_retention_sweep_cycle(as_of=now, mail=mail_purge)
        assert not any(
            w["scope"] == "module" and w["target_code"] == "lookup"
            for w in res_exp["warnings_sent"]
        )
        assert any(c["company_slug"] == ctx.slug for c in res_exp["companies_purged"])


def test_paying_anniversary_invoice_settles_full_total_due_cents_and_renders_itemized_html(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    # Non-commerce Starter ($29.00 plan, $0 commission, total_due_cents=2900)
    with _ephemeral_company(plan_code="starter") as (ctx, owner_email, password):
        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        period_start = datetime(2026, 2, 10, 9, 0, tzinfo=UTC)
        period_end = datetime(2026, 3, 10, 9, 0, tzinfo=UTC)
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET registered_at = :reg, billing_anchor_day = 10, next_billing_at = :nxt "
                    "WHERE company_id = :cid"
                ),
                {"reg": period_start, "nxt": period_end, "cid": ctx.company_id},
            )

        invoices = run_anniversary_billing_cycle(as_of=period_end + timedelta(minutes=1))
        inv = next((i for i in invoices if i["company_id"] == str(ctx.company_id)), None)
        assert inv is not None
        assert inv["invoice_number"].startswith("INV-ANV-")
        assert inv["plan_fee_cents"] == 2900
        assert inv["modules_fee_cents"] == 0
        assert inv["commission_due_cents"] == 0
        assert inv["total_due_cents"] == 2900

        # Printable HTML renders itemized Plan Fee + Module Add-On lines from module_breakdown
        printable = client.get(
            f"/api/admin/billing/invoices/{inv['id']}/printable",
            headers=headers,
        )
        assert printable.status_code == 200, printable.text
        assert "Base Plan Subscription Fee" in printable.text
        assert "Blog &amp; Editorial CMS" in printable.text
        assert "$29.00" in printable.text

        # Owner pays anniversary invoice -> settles full 2900 cents in payment_ledger (NOT 0!)
        pay_resp = client.post(
            f"/api/admin/billing/invoices/{inv['id']}/pay",
            headers=headers,
        )
        assert pay_resp.status_code == 200, pay_resp.text
        pay_body = pay_resp.json()
        assert pay_body["status"] == "processed"
        assert pay_body["invoice"]["status"] == "paid"

        with company_session(ctx) as conn:
            ledger_amount = conn.execute(
                text("SELECT amount_cents FROM payment_ledger WHERE reference_id = :rid"),
                {"rid": inv["id"]},
            ).scalar_one()
        assert int(ledger_amount) == 2900

        # Advisory lock contention prevents overlapping billing/retention workers from racing
        with owner_advisory_lock("msb_anniversary_billing") as acquired_bill:
            assert acquired_bill is True
            assert run_anniversary_billing_cycle(as_of=period_end + timedelta(days=40)) == []

        with owner_advisory_lock("msb_retention_sweep") as acquired_ret:
            assert acquired_ret is True
            skipped = run_retention_sweep_cycle(as_of=period_end + timedelta(days=40))
            assert skipped.get("skipped_locked") is True
            assert skipped["warnings_sent_count"] == 0


def test_subscribe_module_rejected_while_workspace_plan_pending_deletion(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="starter") as (ctx, owner_email, password):
        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        cancel_plan = client.post("/api/admin/billing/plan/cancel", headers=headers)
        assert cancel_plan.status_code == 200, cancel_plan.text

        blocked_sub = client.post("/api/admin/billing/modules/hrm/subscribe", headers=headers)
        assert blocked_sub.status_code == 409, blocked_sub.text
        assert "pending deletion" in blocked_sub.text.lower()

        restore_plan = client.post("/api/admin/billing/plan/restore", headers=headers)
        assert restore_plan.status_code == 200, restore_plan.text

        allowed_sub = client.post("/api/admin/billing/modules/hrm/subscribe", headers=headers)
        assert allowed_sub.status_code == 200, allowed_sub.text


def test_anniversary_and_legacy_close_month_coexist_and_webhook_refund_delta_netting(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="growth") as (ctx, owner_email, password):
        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        assert (
            client.post(
                "/api/admin/billing/modules/commerce/subscribe", headers=headers
            ).status_code
            == 200
        )
        refreshed_ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug(ctx.slug)

        period_start = datetime(2026, 4, 15, 8, 0, tzinfo=UTC)
        period_end = datetime(2026, 5, 15, 8, 0, tzinfo=UTC)
        order_time = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
        webhook_refund_time = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)

        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET registered_at = :reg, billing_anchor_day = 15, next_billing_at = :nxt "
                    "WHERE company_id = :cid"
                ),
                {"reg": period_start, "nxt": period_end, "cid": ctx.company_id},
            )

        # Order ($500) with $100 manual partial refund in order_refunds + $400 subsequent webhook
        # refund reflected in orders.refunded_cents (total refunded = $500, net = $0)
        with company_session(refreshed_ctx) as conn:
            branch_id = conn.execute(
                text("SELECT id FROM branches ORDER BY is_headquarters DESC LIMIT 1")
            ).scalar_one()
            oid = uuid4()
            conn.execute(
                text(
                    "INSERT INTO orders (id, company_id, branch_id, order_number, "
                    "customer_email, customer_name, status, payment_status, total_cents, "
                    "commission_cents, refunded_cents, created_at, updated_at) "
                    "VALUES (:id, :cid, :bid, :num, 'buyer@test.dev', 'Buyer', "
                    "'refunded', 'refunded', 50000, 500, 50000, :cts, :uts)"
                ),
                {
                    "id": oid,
                    "cid": ctx.company_id,
                    "bid": branch_id,
                    "num": f"ORD-MIX-{uuid4().hex[:6]}",
                    "cts": order_time,
                    "uts": webhook_refund_time,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO order_refunds (id, company_id, order_id, branch_id, "
                    "amount_cents, commission_reversal_cents, reason, created_at) "
                    "VALUES (:id, :cid, :oid, :bid, 10000, 100, 'Partial manual refund', :ts)"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "oid": oid,
                    "bid": branch_id,
                    "ts": order_time + timedelta(hours=2),
                },
            )

        invoices = run_anniversary_billing_cycle(as_of=period_end + timedelta(minutes=1))
        anv_inv = next((i for i in invoices if i["company_id"] == str(ctx.company_id)), None)
        assert anv_inv is not None
        assert anv_inv["invoice_number"].startswith("INV-ANV-")
        assert anv_inv["invoice_type"] == "anniversary"
        assert anv_inv["billing_month"] == "2026-05"
        assert anv_inv["gross_sales_cents"] == 50000
        assert anv_inv["refunds_cents"] == 50000  # 10000 manual + 40000 webhook delta, no double
        assert anv_inv["net_sales_cents"] == 0
        assert anv_inv["commission_due_cents"] == 0

        # Legacy close-month for the exact same YYYY-MM ("2026-05") MUST coexist without collision!
        legacy_resp = client.post(
            "/api/admin/billing/close-month",
            headers=headers,
            json={"billing_month": "2026-05"},
        )
        assert legacy_resp.status_code == 200, legacy_resp.text
        legacy_inv = legacy_resp.json()
        assert legacy_inv["id"] != anv_inv["id"]
        assert legacy_inv["invoice_number"].startswith("INV-1PCT-")
        assert legacy_inv["invoice_type"] == "commission"
        assert legacy_inv["billing_month"] == "2026-05"

        # Both invoices appear together in company billing overview
        bill = client.get("/api/admin/billing", headers=headers).json()
        may_invoices = [i for i in bill["invoices"] if i["billing_month"] == "2026-05"]
        assert len(may_invoices) == 2
        assert {i["invoice_type"] for i in may_invoices} == {"anniversary", "commission"}
