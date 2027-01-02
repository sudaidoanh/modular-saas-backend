from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.organization.audit.application.outbox_worker_cli import run_outbox_relay_cycle
from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue
from app.shared_kernel.presentation.dependencies import get_mail_adapter
from tests.conftest import login_as


@pytest.fixture(autouse=True)
def _pause_outbox_auto_dispatch_for_manual_relay_tests() -> Iterator[None]:
    dynamic_outbox_queue.pause_auto_dispatch()
    dynamic_outbox_queue.wait_until_idle(timeout=5.0)
    try:
        yield
    finally:
        dynamic_outbox_queue.resume_auto_dispatch()


def _send_signed_webhook(
    client: TestClient, company_slug: str, payload: dict[str, object]
) -> dict[str, object]:
    raw = json.dumps(payload).encode("utf-8")
    sig = SandboxPaymentGateway().sign_webhook_payload(raw)
    resp = client.post(
        "/api/payments/webhook",
        headers={"X-Company-Slug": company_slug, "X-Sandbox-Signature": sig},
        content=raw,
    )
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def _get_two_active_branches(
    client: TestClient, owner_headers: dict[str, str]
) -> tuple[dict[str, str], dict[str, str]]:
    branches = [
        b
        for b in client.get("/api/admin/branches", headers=owner_headers).json()
        if b.get("is_active", True)
    ]
    assert len(branches) >= 2, "Expected at least 2 active seeded branches"
    return branches[0], branches[1]


def _cleanup_user_by_email(email: str) -> None:
    with control_session() as conn:
        conn.execute(
            text("DELETE FROM public.users WHERE lower(email) = lower(:email)"),
            {"email": email},
        )


def test_audit_logs_branch_scope_and_outbox_relay_flow(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    acct_token = login_as(client, "accountant@kuro.dev")
    acct_headers = {"Authorization": f"Bearer {acct_token}", "X-Company-Slug": "kuro-group"}
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    # RBAC check: seller lacks Permission.ISOLATION_INSPECT -> 403
    assert client.get("/api/admin/audit/logs", headers=seller_headers).status_code == 403
    assert client.get("/api/admin/audit/outbox", headers=seller_headers).status_code == 403
    assert client.post("/api/admin/audit/outbox/relay", headers=seller_headers).status_code == 403

    branch_a, branch_b = _get_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]
    branch_b_id = branch_b["id"]

    original_layout = client.get("/api/admin/layout", headers=owner_headers).json()
    period_month = "2099-11"
    sku = f"AUD-{uuid4().hex[:6].upper()}"
    mgr_b_email = f"audit-mgr-b-{uuid4().hex[:8]}@kuro.dev"
    mgr_b_password = "AuditMgrPassword123!"

    product_id: str | None = None
    order_id: str | None = None
    refund_id: str | None = None
    transfer_ab_id: str | None = None
    transfer_ba_id: str | None = None
    mgr_b_user_id: str | None = None
    created_mgr_b_user_id: str | None = None
    layout_modified = False

    try:
        # 1. Create product on Branch A & transfer stock A -> B and B -> A
        prod_resp = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": sku,
                "name": "Audit Trail Test Jacket",
                "branch_id": branch_a_id,
                "price_cents": 12000,
                "stock_qty": 10,
            },
        )
        assert prod_resp.status_code == 201, prod_resp.text
        product_id = prod_resp.json()["id"]

        tr_ab = client.post(
            "/api/admin/inventory/transfers",
            headers=owner_headers,
            json={
                "product_id": product_id,
                "from_branch_id": branch_a_id,
                "to_branch_id": branch_b_id,
                "quantity": 4,
                "notes": "Audit transfer A to B",
            },
        )
        assert tr_ab.status_code == 201, tr_ab.text
        transfer_ab_id = tr_ab.json()["id"]

        tr_ba = client.post(
            "/api/admin/inventory/transfers",
            headers=owner_headers,
            json={
                "product_id": product_id,
                "from_branch_id": branch_b_id,
                "to_branch_id": branch_a_id,
                "quantity": 1,
                "notes": "Audit transfer B to A",
            },
        )
        assert tr_ba.status_code == 201, tr_ba.text
        transfer_ba_id = tr_ba.json()["id"]

        # 2. Accounting period lock & unlock
        lock_resp = client.post(
            "/api/admin/accounting/period-locks",
            headers=acct_headers,
            json={"period_month": period_month},
        )
        assert lock_resp.status_code == 201, lock_resp.text

        unlock_resp = client.delete(
            f"/api/admin/accounting/period-locks/{period_month}",
            headers=acct_headers,
        )
        assert unlock_resp.status_code == 204, unlock_resp.text

        # 3. Order + settle + refund on Branch A (records audit log + enqueues email.order_refund)
        order_resp = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_a_id,
                "customer_name": "Audit Refund Customer",
                "customer_email": "audit-refund-buyer@example.test",
                "items": [{"product_id": product_id, "quantity": 1}],
            },
        )
        assert order_resp.status_code == 201, order_resp.text
        order_data = order_resp.json()
        order_id = order_data["order_id"]

        _send_signed_webhook(
            client,
            "kuro-group",
            {
                "flow_type": "order",
                "reference_id": order_id,
                "intent_id": order_data["intent_id"],
                "event_type": "payment.succeeded",
                "idempotency_key": f"audit-settle-{order_id}",
            },
        )

        ref_resp = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=owner_headers,
            json={
                "amount_cents": 6000,
                "reason": "Audit test partial refund",
                "restock_items": False,
            },
        )
        assert ref_resp.status_code == 201, ref_resp.text
        refund_id = ref_resp.json()["refund"]["id"]

        # 4. Workspace layout update
        layout_resp = client.put(
            "/api/admin/layout",
            headers=owner_headers,
            json={
                "brand_name": original_layout["brand_name"],
                "tagline": original_layout["tagline"],
                "accent_color": original_layout["accent_color"],
                "surface_theme": original_layout["surface_theme"],
                "seo_title": original_layout["seo_title"],
                "seo_description": original_layout["seo_description"],
                "seo_keywords": original_layout["seo_keywords"],
                "header_menu": original_layout["header_menu"],
                "homepage_blocks": original_layout["homepage_blocks"],
                "sidebar_items": original_layout["sidebar_items"],
                "dashboard_panels": original_layout["dashboard_panels"],
            },
        )
        assert layout_resp.status_code == 200, layout_resp.text
        layout_modified = True

        # 5. Invite branch_manager scoped to Branch B (records team.invite + email.team_invite)
        invite_resp = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": mgr_b_email,
                "full_name": "Audit Branch B Manager",
                "password": mgr_b_password,
                "role": "branch_manager",
                "branch_id": branch_b_id,
            },
        )
        assert invite_resp.status_code == 201, invite_resp.text
        mgr_b_user_id = invite_resp.json()["user_id"]
        created_mgr_b_user_id = mgr_b_user_id

        # 6. Verify GET /api/admin/audit/logs for company owner
        logs_resp = client.get("/api/admin/audit/logs?page=1&page_size=100", headers=owner_headers)
        assert logs_resp.status_code == 200, logs_resp.text
        assert "x-total-count" in {k.lower() for k in logs_resp.headers}
        total_logs = int(logs_resp.headers["X-Total-Count"])
        logs = logs_resp.json()
        assert total_logs >= len(logs) >= 6

        # Verify transfer A->B audit log
        tr_ab_log = next(
            (
                row
                for row in logs
                if row["action"] == "inventory.stock_transfer"
                and row["resource_id"] == transfer_ab_id
            ),
            None,
        )
        assert tr_ab_log is not None
        assert tr_ab_log["actor_email"] == "owner@kuro.dev"
        assert tr_ab_log["branch_id"] == branch_a_id
        assert tr_ab_log["branch_name"] == branch_a["name"]
        assert isinstance(tr_ab_log["metadata"], dict)

        # Verify period lock & unlock audit logs
        lock_log = next(
            (
                row
                for row in logs
                if row["action"] == "accounting.period_lock" and row["resource_id"] == period_month
            ),
            None,
        )
        assert lock_log is not None
        assert lock_log["actor_email"] == "accountant@kuro.dev"

        unlock_log = next(
            (
                row
                for row in logs
                if row["action"] == "accounting.period_unlock"
                and row["resource_id"] == period_month
            ),
            None,
        )
        assert unlock_log is not None
        assert unlock_log["actor_email"] == "accountant@kuro.dev"

        # Verify order refund audit log
        refund_log = next(
            (
                row
                for row in logs
                if row["action"] == "order.refund" and row["resource_id"] == order_id
            ),
            None,
        )
        assert refund_log is not None
        assert refund_log["actor_email"] == "owner@kuro.dev"
        assert refund_log["branch_id"] == branch_a_id
        assert refund_log["metadata"]["refund_id"] == refund_id

        # Verify workspace layout update & team invite audit logs
        assert any(row["action"] == "workspace.layout_updated" for row in logs)
        assert any(
            row["action"] == "team.invite" and row["resource_id"] == mgr_b_user_id for row in logs
        )

        # Verify filtering by action + q + pagination
        filtered = client.get(
            f"/api/admin/audit/logs?action=order.refund&q={order_id}",
            headers=owner_headers,
        )
        assert filtered.status_code == 200, filtered.text
        assert int(filtered.headers["X-Total-Count"]) == 1
        assert filtered.json()[0]["resource_id"] == order_id

        # 7. Branch-scoped branch_manager on Branch B ONLY sees Branch B's audit logs
        mgr_b_token = login_as(client, mgr_b_email, mgr_b_password)
        mgr_b_headers = {
            "Authorization": f"Bearer {mgr_b_token}",
            "X-Company-Slug": "kuro-group",
        }
        mgr_b_logs_resp = client.get("/api/admin/audit/logs", headers=mgr_b_headers)
        assert mgr_b_logs_resp.status_code == 200, mgr_b_logs_resp.text
        mgr_b_logs = mgr_b_logs_resp.json()
        assert len(mgr_b_logs) >= 1
        assert all(row["branch_id"] == branch_b_id for row in mgr_b_logs)
        assert any(
            row["action"] == "inventory.stock_transfer" and row["resource_id"] == transfer_ba_id
            for row in mgr_b_logs
        )
        # Must NOT see Branch A's refund or Branch A's transfer
        assert all(row["resource_id"] != order_id for row in mgr_b_logs)
        assert all(row["resource_id"] != transfer_ab_id for row in mgr_b_logs)

        # Explicitly requesting Branch A logs as Branch B manager -> 403
        forbidden_branch_a = client.get(
            f"/api/admin/audit/logs?branch_id={branch_a_id}",
            headers=mgr_b_headers,
        )
        assert forbidden_branch_a.status_code == 403, forbidden_branch_a.text

        # Branch-scoped actor cannot inspect or relay company-wide outbox -> 403
        forbidden_outbox_get = client.get("/api/admin/audit/outbox", headers=mgr_b_headers)
        assert forbidden_outbox_get.status_code == 403, forbidden_outbox_get.text
        forbidden_outbox_relay = client.post(
            "/api/admin/audit/outbox/relay",
            headers=mgr_b_headers,
        )
        assert forbidden_outbox_relay.status_code == 403, forbidden_outbox_relay.text

        # 8. Outbox inspection: pending email.order_refund event exists
        outbox_pending_resp = client.get(
            "/api/admin/audit/outbox?status=pending&page=1&page_size=100",
            headers=owner_headers,
        )
        assert outbox_pending_resp.status_code == 200, outbox_pending_resp.text
        assert int(outbox_pending_resp.headers["X-Total-Count"]) >= 1
        pending_events = outbox_pending_resp.json()
        refund_event = next(
            (
                ev
                for ev in pending_events
                if ev["event_type"] == "email.order_refund" and ev["aggregate_id"] == order_id
            ),
            None,
        )
        assert refund_event is not None
        assert refund_event["status"] == "pending"
        assert refund_event["payload"]["to_email"] == "audit-refund-buyer@example.test"
        refund_event_id = refund_event["id"]

        # 9. Relay pending outbox events -> status transitions to 'sent'
        # Use a deterministic delivering MailPort override so CI without Mailpit stays green
        relayed_emails: list[dict[str, Any]] = []

        class _DeliveringMailAdapter:
            def send_email(
                self,
                to_email: str,
                subject: str,
                body_text: str,
                html_body: str | None = None,
            ) -> dict[str, Any]:
                relayed_emails.append(
                    {"to_email": to_email, "subject": subject, "body_text": body_text}
                )
                return {"delivered": True, "to": to_email, "subject": subject}

        app.dependency_overrides[get_mail_adapter] = _DeliveringMailAdapter
        try:
            relay_resp = client.post("/api/admin/audit/outbox/relay", headers=owner_headers)
        finally:
            app.dependency_overrides.pop(get_mail_adapter, None)
        assert relay_resp.status_code == 200, relay_resp.text
        relay_body = relay_resp.json()
        assert relay_body["relayed_count"] >= 1
        assert relay_body["failed_count"] == 0
        assert relay_body["dead_lettered_count"] == 0
        assert any(e["to_email"] == "audit-refund-buyer@example.test" for e in relayed_emails)

        outbox_sent_resp = client.get(
            "/api/admin/audit/outbox?status=sent&page=1&page_size=100",
            headers=owner_headers,
        )
        assert outbox_sent_resp.status_code == 200, outbox_sent_resp.text
        sent_event = next(
            (ev for ev in outbox_sent_resp.json() if ev["id"] == refund_event_id),
            None,
        )
        assert sent_event is not None
        assert sent_event["status"] == "sent"
        assert sent_event["attempts"] == 1
        assert sent_event["processed_at"] is not None

        # 10. Team update & revoke also emit audit logs
        upd_resp = client.patch(
            f"/api/admin/team/{mgr_b_user_id}",
            headers=owner_headers,
            json={"role": "seller"},
        )
        assert upd_resp.status_code == 200, upd_resp.text

        del_resp = client.delete(f"/api/admin/team/{mgr_b_user_id}", headers=owner_headers)
        assert del_resp.status_code == 204, del_resp.text
        revoked_id = mgr_b_user_id
        mgr_b_user_id = None

        team_logs = client.get(
            f"/api/admin/audit/logs?q={revoked_id}",
            headers=owner_headers,
        ).json()
        actions_for_member = {row["action"] for row in team_logs}
        assert {"team.invite", "team.update", "team.revoke"}.issubset(actions_for_member)
    finally:
        client.delete(
            f"/api/admin/accounting/period-locks/{period_month}",
            headers=acct_headers,
        )
        if layout_modified:
            client.put(
                "/api/admin/layout",
                headers=owner_headers,
                json={
                    "brand_name": original_layout["brand_name"],
                    "tagline": original_layout["tagline"],
                    "accent_color": original_layout["accent_color"],
                    "surface_theme": original_layout["surface_theme"],
                    "seo_title": original_layout["seo_title"],
                    "seo_description": original_layout["seo_description"],
                    "seo_keywords": original_layout["seo_keywords"],
                    "header_menu": original_layout["header_menu"],
                    "homepage_blocks": original_layout["homepage_blocks"],
                    "sidebar_items": original_layout["sidebar_items"],
                    "dashboard_panels": original_layout["dashboard_panels"],
                },
            )
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        with company_session(ctx) as conn:
            if order_id:
                if refund_id:
                    conn.execute(
                        text("DELETE FROM journal_entries WHERE reference_id = :rid"),
                        {"rid": UUID(refund_id)},
                    )
                conn.execute(
                    text("DELETE FROM journal_entries WHERE reference_id = :oid"),
                    {"oid": UUID(order_id)},
                )
                conn.execute(
                    text("DELETE FROM payment_ledger WHERE reference_id = :oid"),
                    {"oid": UUID(order_id)},
                )
                conn.execute(
                    text("DELETE FROM orders WHERE id = :oid"),
                    {"oid": UUID(order_id)},
                )
                conn.execute(
                    text("DELETE FROM outbox_events WHERE aggregate_id = :aid"),
                    {"aid": order_id},
                )
                conn.execute(
                    text("DELETE FROM audit_logs WHERE resource_id = :rid"),
                    {"rid": order_id},
                )
            for tr_id in (transfer_ab_id, transfer_ba_id):
                if tr_id:
                    conn.execute(
                        text("DELETE FROM audit_logs WHERE resource_id = :rid"),
                        {"rid": tr_id},
                    )
            conn.execute(
                text("DELETE FROM audit_logs WHERE resource_id = :pm"),
                {"pm": period_month},
            )
            if created_mgr_b_user_id:
                conn.execute(
                    text("DELETE FROM audit_logs WHERE resource_id = :uid"),
                    {"uid": created_mgr_b_user_id},
                )
                conn.execute(
                    text("DELETE FROM outbox_events WHERE aggregate_id = :uid"),
                    {"uid": created_mgr_b_user_id},
                )
        if order_id:
            with control_session() as conn:
                conn.execute(
                    text("DELETE FROM public.commission_accruals WHERE order_id = :oid"),
                    {"oid": UUID(order_id)},
                )
                conn.execute(
                    text("DELETE FROM public.payment_webhook_events WHERE reference_id = :oid"),
                    {"oid": UUID(order_id)},
                )
        if product_id:
            client.delete(f"/api/admin/products/{product_id}", headers=owner_headers)
        if mgr_b_user_id:
            client.delete(f"/api/admin/team/{mgr_b_user_id}", headers=owner_headers)
        _cleanup_user_by_email(mgr_b_email)


def test_hrm_payroll_run_records_audit_log(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    branch_a, _ = _get_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]
    pay_month = "2098-05"
    run_id: str | None = None
    journal_entry_id: str | None = None

    try:
        resp = client.post(
            "/api/admin/hrm/payroll/run",
            headers=owner_headers,
            json={"pay_month": pay_month, "branch_id": branch_a_id},
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        run_id = body["id"]
        journal_entry_id = body["journal_entry_id"]

        logs = client.get(
            f"/api/admin/audit/logs?action=hrm.payroll_run&q={run_id}",
            headers=owner_headers,
        )
        assert logs.status_code == 200, logs.text
        items = logs.json()
        assert len(items) == 1
        assert items[0]["actor_email"] == "owner@kuro.dev"
        assert items[0]["branch_id"] == branch_a_id
        assert items[0]["metadata"]["pay_month"] == pay_month
    finally:
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        with company_session(ctx) as conn:
            if run_id:
                conn.execute(
                    text("DELETE FROM payroll_runs WHERE id = :id"),
                    {"id": UUID(run_id)},
                )
                conn.execute(
                    text("DELETE FROM audit_logs WHERE resource_id = :rid"),
                    {"rid": run_id},
                )
            if journal_entry_id:
                conn.execute(
                    text("DELETE FROM journal_entries WHERE id = :id"),
                    {"id": UUID(journal_entry_id)},
                )


def test_outbox_relay_retries_and_dead_letters_after_max_attempts(client: TestClient) -> None:
    _ = client  # ensure seed / schema bootstrap has run
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    outbox_repo = SqlAlchemyOutboxRepository()
    audit_repo = SqlAlchemyAuditRepository()

    class _FailingMailPort:
        def send_email(
            self,
            to_email: str,
            subject: str,
            body_text: str,
            html_body: str | None = None,
        ) -> dict[str, Any]:
            raise RuntimeError(f"SMTP relay connection refused for {to_email}")

    class _NoopMailPort:
        def send_email(
            self,
            to_email: str,
            subject: str,
            body_text: str,
            html_body: str | None = None,
        ) -> dict[str, Any]:
            return {"delivered": True, "to": to_email, "subject": subject}

    # Drain any pre-existing pending events so counts below are deterministic
    outbox_repo.relay_pending_events(ctx, _NoopMailPort())

    synthetic_agg_id = f"dlq-test-{uuid4().hex[:10]}"
    enqueued_id: str | None = None
    audit_id: str | None = None
    try:
        # Also verify standalone audit record_event (without caller conn)
        audit_row = audit_repo.record_event(
            ctx=ctx,
            actor_email="owner@kuro.dev",
            actor_role="company_owner",
            action="test.synthetic_check",
            resource_type="synthetic",
            resource_id=synthetic_agg_id,
            metadata={"probe": True},
        )
        audit_id = audit_row["id"]

        ev = outbox_repo.enqueue_event(
            ctx=ctx,
            aggregate_type="synthetic_test",
            aggregate_id=synthetic_agg_id,
            event_type="email.synthetic_failure",
            payload={
                "to_email": "dlq-recipient@example.test",
                "subject": "Will Fail 3 Times",
                "body_text": "Simulated transient SMTP outage",
            },
            max_attempts=3,
        )
        enqueued_id = ev["id"]
        assert ev["status"] == "pending"
        assert ev["attempts"] == 0

        failing_mail = _FailingMailPort()

        # Attempt 1 -> stays pending, attempts == 1
        r1 = outbox_repo.relay_pending_events(ctx, failing_mail)
        assert r1["failed_count"] == 1
        assert r1["dead_lettered_count"] == 0
        pending_1, _ = outbox_repo.list_events_paginated(ctx, status="pending")
        row_1 = next(e for e in pending_1 if e["id"] == enqueued_id)
        assert row_1["status"] == "pending"
        assert row_1["attempts"] == 1
        assert "SMTP relay connection refused" in row_1["last_error"]

        # Attempt 2 -> stays pending, attempts == 2
        r2 = outbox_repo.relay_pending_events(ctx, failing_mail)
        assert r2["failed_count"] == 1
        assert r2["dead_lettered_count"] == 0
        pending_2, _ = outbox_repo.list_events_paginated(ctx, status="pending")
        row_2 = next(e for e in pending_2 if e["id"] == enqueued_id)
        assert row_2["status"] == "pending"
        assert row_2["attempts"] == 2

        # Attempt 3 -> transitions to dead_lettered, attempts == 3
        r3 = outbox_repo.relay_pending_events(ctx, failing_mail)
        assert r3["failed_count"] == 0
        assert r3["dead_lettered_count"] == 1
        dlq_rows, _ = outbox_repo.list_events_paginated(ctx, status="dead_lettered")
        row_3 = next(e for e in dlq_rows if e["id"] == enqueued_id)
        assert row_3["status"] == "dead_lettered"
        assert row_3["attempts"] == 3
        assert "SMTP relay connection refused" in row_3["last_error"]
        assert row_3["processed_at"] is not None

        # Attempt 4 -> dead-lettered row is no longer claimed
        r4 = outbox_repo.relay_pending_events(ctx, failing_mail)
        assert r4 == {"relayed_count": 0, "failed_count": 0, "dead_lettered_count": 0}

        # Verify worker CLI function runs cleanly across all active companies
        cli_summary = run_outbox_relay_cycle(mail=_NoopMailPort())
        assert cli_summary["companies_processed"] >= 2
        assert "kuro-group" in cli_summary["companies"]
        assert cli_summary["errors"] == {}
    finally:
        with company_session(ctx) as conn:
            if enqueued_id:
                conn.execute(
                    text("DELETE FROM outbox_events WHERE id = :id"),
                    {"id": UUID(enqueued_id)},
                )
            if audit_id:
                conn.execute(
                    text("DELETE FROM audit_logs WHERE id = :id"),
                    {"id": UUID(audit_id)},
                )


def test_outbox_relay_handles_non_raising_delivered_false_and_dead_letters(
    client: TestClient,
) -> None:
    _ = client
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    outbox_repo = SqlAlchemyOutboxRepository()

    class _NonRaisingFailedMailPort:
        """Simulates SmtpMailAdapter returning delivered=False without raising."""

        def send_email(
            self,
            to_email: str,
            subject: str,
            body_text: str,
            html_body: str | None = None,
        ) -> dict[str, Any]:
            return {
                "delivered": False,
                "to": to_email,
                "subject": subject,
                "error": "SMTP connection refused",
            }

    class _NoopMailPort:
        def send_email(
            self,
            to_email: str,
            subject: str,
            body_text: str,
            html_body: str | None = None,
        ) -> dict[str, Any]:
            return {"delivered": True, "to": to_email, "subject": subject}

    # Drain any pre-existing pending events for deterministic counts
    outbox_repo.relay_pending_events(ctx, _NoopMailPort())

    synthetic_agg_id = f"dlq-delivered-false-{uuid4().hex[:10]}"
    enqueued_id: str | None = None
    try:
        ev = outbox_repo.enqueue_event(
            ctx=ctx,
            aggregate_type="synthetic_smtp_test",
            aggregate_id=synthetic_agg_id,
            event_type="email.smtp_down",
            payload={
                "to_email": "smtp-down@example.test",
                "subject": "SMTP Down Test",
                "body_text": "Should retry and dead-letter when delivered=False",
            },
            max_attempts=3,
        )
        enqueued_id = ev["id"]
        failing_adapter = _NonRaisingFailedMailPort()

        # Attempt 1 -> pending, attempts == 1, last_error populated
        r1 = outbox_repo.relay_pending_events(
            ctx, failing_adapter, retry_backoff_seconds=0, target_event_id=enqueued_id
        )
        assert r1 == {"relayed_count": 0, "failed_count": 1, "dead_lettered_count": 0}
        pending_1, _ = outbox_repo.list_events_paginated(ctx, status="pending")
        row_1 = next(e for e in pending_1 if e["id"] == enqueued_id)
        assert row_1["attempts"] == 1
        assert "SMTP connection refused" in row_1["last_error"]

        # Attempt 2 -> pending, attempts == 2
        r2 = outbox_repo.relay_pending_events(
            ctx, failing_adapter, retry_backoff_seconds=0, target_event_id=enqueued_id
        )
        assert r2 == {"relayed_count": 0, "failed_count": 1, "dead_lettered_count": 0}

        # Attempt 3 -> transitions to dead_lettered, attempts == 3
        r3 = outbox_repo.relay_pending_events(
            ctx, failing_adapter, retry_backoff_seconds=0, target_event_id=enqueued_id
        )
        assert r3 == {"relayed_count": 0, "failed_count": 0, "dead_lettered_count": 1}
        dlq_rows, _ = outbox_repo.list_events_paginated(ctx, status="dead_lettered")
        row_3 = next(e for e in dlq_rows if e["id"] == enqueued_id)
        assert row_3["status"] == "dead_lettered"
        assert row_3["attempts"] == 3
        assert "SMTP connection refused" in row_3["last_error"]
        assert row_3["processed_at"] is not None
    finally:
        if enqueued_id:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM outbox_events WHERE id = :id"),
                    {"id": UUID(enqueued_id)},
                )


def test_outbox_relay_releases_db_transaction_during_smtp_io(client: TestClient) -> None:
    _ = client
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    outbox_repo = SqlAlchemyOutboxRepository()

    class _NoopMailPort:
        def send_email(
            self,
            to_email: str,
            subject: str,
            body_text: str,
            html_body: str | None = None,
        ) -> dict[str, Any]:
            return {"delivered": True, "to": to_email, "subject": subject}

    # Drain pre-existing pending events for deterministic run
    outbox_repo.relay_pending_events(ctx, _NoopMailPort())

    synthetic_agg_id = f"short-tx-{uuid4().hex[:10]}"
    enqueued_id: str | None = None
    observed_statuses: list[str] = []

    try:
        ev = outbox_repo.enqueue_event(
            ctx=ctx,
            aggregate_type="synthetic_tx_test",
            aggregate_id=synthetic_agg_id,
            event_type="email.short_tx_probe",
            payload={
                "to_email": "short-tx@example.test",
                "subject": "Short Transaction Probe",
                "body_text": "Verify DB lock is released before SMTP I/O",
            },
            max_attempts=3,
        )
        enqueued_id = ev["id"]
        target_uuid = UUID(enqueued_id)

        class _InspectingMailPort:
            def send_email(
                self,
                to_email: str,
                subject: str,
                body_text: str,
                html_body: str | None = None,
            ) -> dict[str, Any]:
                # Must succeed without LockNotAvailable and observe 'processing'
                with company_session(ctx) as probe_conn:
                    row = (
                        probe_conn.execute(
                            text(
                                "SELECT status FROM outbox_events WHERE id = :id FOR UPDATE NOWAIT"
                            ),
                            {"id": target_uuid},
                        )
                        .mappings()
                        .one()
                    )
                    observed_statuses.append(str(row["status"]))
                return {"delivered": True, "to": to_email, "subject": subject}

        summary = outbox_repo.relay_pending_events(
            ctx, _InspectingMailPort(), target_event_id=enqueued_id
        )
        assert summary == {"relayed_count": 1, "failed_count": 0, "dead_lettered_count": 0}
        assert observed_statuses == ["processing"]

        sent_rows, _ = outbox_repo.list_events_paginated(ctx, status="sent")
        sent_row = next(e for e in sent_rows if e["id"] == enqueued_id)
        assert sent_row["status"] == "sent"
        assert sent_row["attempts"] == 1
        assert sent_row["processed_at"] is not None
    finally:
        if enqueued_id:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM outbox_events WHERE id = :id"),
                    {"id": UUID(enqueued_id)},
                )
