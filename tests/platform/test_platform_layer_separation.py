from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from scripts.check_architecture import scan_tree
from sqlalchemy import text

from app.platform.application.service import PlatformApplicationService
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.platform.payments.application.use_cases import UnifiedPaymentWebhookUseCase
from app.platform.payments.infrastructure.repository import SqlAlchemyPaymentWebhookRepository
from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.platform.presentation import (
    company_billing_router,
    payments_router,
    platform_admin_router,
    schemas,
)
from app.platform.presentation import ws_router as platform_ws_router
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.infrastructure.security.principal_repository import (
    SqlAlchemyPrincipalRepository,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_shared_kernel_and_platform_pass_architecture_scanner() -> None:
    violations = scan_tree(REPO_ROOT, scopes=["app/shared_kernel", "app/platform"])
    assert violations == [], f"Unexpected architecture violations: {violations}"


def test_platform_presentation_schemas_and_split_routers_exist() -> None:
    expected_schemas = (
        "ProvisionCompanyRequest",
        "MonthlyCloseRequest",
        "MarkOverdueRequest",
        "CompanyStatusUpdateRequest",
        "PlanUpdateRequest",
        "UnifiedPaymentSimulateRequest",
    )
    for schema_name in expected_schemas:
        assert hasattr(schemas, schema_name), f"Missing schema {schema_name}"

    assert len(platform_admin_router.router.routes) == 13
    assert len(platform_ws_router.router.routes) == 1
    assert len(company_billing_router.router.routes) == 9
    assert len(payments_router.router.routes) == 2


def test_principal_repository_loads_existing_user_and_returns_none_for_missing() -> None:
    repo = SqlAlchemyPrincipalRepository()

    with control_session() as conn:
        row = (
            conn.execute(text("SELECT id FROM public.users WHERE lower(email) = 'owner@kuro.dev'"))
            .mappings()
            .first()
        )
    assert row is not None
    user_id = UUID(str(row["id"]))

    principal = repo.load_principal(user_id)
    assert principal is not None
    assert principal.user_id == user_id
    assert principal.email == "owner@kuro.dev"
    assert "kuro-group" in principal.memberships

    assert repo.load_principal(uuid4()) is None


def test_plan_repository_seed_default_plans_runs_under_control_session() -> None:
    repo = SqlAlchemyPlanRepository()
    repo.seed_default_plans()
    plans = repo.list_plans()
    codes = {p["code"] for p in plans}
    assert {"starter", "growth", "enterprise"}.issubset(codes)


def test_payment_webhook_repository_idempotency_and_use_case_duplicate_short_circuit() -> None:
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    repo = SqlAlchemyPaymentWebhookRepository()
    idem_key = f"test-idem-{uuid4()}"
    ref_id = uuid4()

    try:
        assert repo.record_idempotency_key(
            idempotency_key=idem_key,
            company_id=ctx.company_id,
            flow_type="order",
            reference_id=ref_id,
            event_type="payment.succeeded",
        )
        assert not repo.record_idempotency_key(
            idempotency_key=idem_key,
            company_id=ctx.company_id,
            flow_type="order",
            reference_id=ref_id,
            event_type="payment.succeeded",
        )

        class _NoOpMail:
            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            def send_email(
                self,
                to_email: str,
                subject: str,
                body_text: str,
                html_body: str | None = None,
            ) -> dict[str, Any]:
                self.calls.append({"to": to_email, "subject": subject})
                return {"delivered": True}

        gateway = SandboxPaymentGateway()
        mail = _NoOpMail()
        raw = json.dumps(
            {
                "flow_type": "order",
                "reference_id": str(ref_id),
                "intent_id": f"pi_{str(ref_id)[:8]}",
                "event_type": "payment.succeeded",
                "idempotency_key": idem_key,
            }
        ).encode("utf-8")
        sig = gateway.sign_webhook_payload(raw)

        result = UnifiedPaymentWebhookUseCase(gateway, mail).execute(ctx, raw, sig)
        assert result["status"] == "duplicate_ignored"
        assert result["idempotency_key"] == idem_key
        assert mail.calls == []
    finally:
        with control_session() as conn:
            conn.execute(
                text("DELETE FROM public.payment_webhook_events WHERE idempotency_key = :k"),
                {"k": idem_key},
            )


def test_platform_application_service_directory_and_invoice_idor_guard() -> None:
    svc = PlatformApplicationService()
    directory = svc.get_public_directory("local", "http://localhost:8025")
    assert directory["cloud_provider"] == "local"
    assert directory["mailpit_ui_url"] == "http://localhost:8025"
    assert len(directory["plans"]) >= 3
    assert len(directory["companies"]) >= 2

    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    billing = svc.get_company_billing_overview(ctx)
    assert billing["plan_code"] == ctx.plan_code
    assert billing["max_branches"] == ctx.max_branches
    assert len(billing["available_plans"]) >= 3

    with pytest.raises(NotFoundError):
        svc.render_company_printable_invoice(ctx, uuid4())


def _post_raw_webhook(client: TestClient, slug: str, raw: bytes) -> Any:
    sig = SandboxPaymentGateway().sign_webhook_payload(raw)
    return client.post(
        "/api/payments/webhook",
        headers={"X-Company-Slug": slug, "X-Sandbox-Signature": sig},
        content=raw,
    )


def test_payment_webhook_invalid_payloads_return_422_and_do_not_poison_idempotency(
    client: TestClient,
) -> None:
    # 1. Malformed JSON -> 422
    r_bad_json = _post_raw_webhook(client, "kuro-group", b"{not-json")
    assert r_bad_json.status_code == 422

    # 2. Non-object JSON -> 422
    r_list = _post_raw_webhook(client, "kuro-group", b"[]")
    assert r_list.status_code == 422

    # 3. Missing idempotency_key -> 422
    r_no_idem = _post_raw_webhook(
        client,
        "kuro-group",
        json.dumps(
            {
                "flow_type": "order",
                "reference_id": str(uuid4()),
                "event_type": "payment.succeeded",
            }
        ).encode("utf-8"),
    )
    assert r_no_idem.status_code == 422

    # 4. Invalid UUID reference_id -> 422
    r_bad_uuid = _post_raw_webhook(
        client,
        "kuro-group",
        json.dumps(
            {
                "flow_type": "order",
                "reference_id": "not-a-uuid",
                "event_type": "payment.succeeded",
                "idempotency_key": f"bad-uuid-{uuid4()}",
            }
        ).encode("utf-8"),
    )
    assert r_bad_uuid.status_code == 422

    # 5. Missing event_type -> 422
    r_no_event = _post_raw_webhook(
        client,
        "kuro-group",
        json.dumps(
            {
                "flow_type": "order",
                "reference_id": str(uuid4()),
                "idempotency_key": f"no-evt-{uuid4()}",
            }
        ).encode("utf-8"),
    )
    assert r_no_event.status_code == 422

    # 6. Unsupported flow_type -> 422 AND does NOT poison idempotency_key
    reused_key = f"poison-check-{uuid4()}"
    try:
        r_bad_flow = _post_raw_webhook(
            client,
            "kuro-group",
            json.dumps(
                {
                    "flow_type": "bogus_flow",
                    "reference_id": str(uuid4()),
                    "event_type": "payment.succeeded",
                    "idempotency_key": reused_key,
                }
            ).encode("utf-8"),
        )
        assert r_bad_flow.status_code == 422

        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT status FROM public.payment_webhook_events "
                        "WHERE idempotency_key = :k"
                    ),
                    {"k": reused_key},
                )
                .mappings()
                .first()
            )
        assert row is None, "Invalid flow_type must not poison public.payment_webhook_events"
    finally:
        with control_session() as conn:
            conn.execute(
                text("DELETE FROM public.payment_webhook_events WHERE idempotency_key = :k"),
                {"k": reused_key},
            )


def test_payment_webhook_releases_pending_on_error_and_failed_order_has_zero_commission(
    client: TestClient,
) -> None:
    retry_key = f"retry-order-{uuid4()}"
    failed_key = f"failed-order-{uuid4()}"
    created_order_id: UUID | None = None
    created_branch_id: UUID | None = None
    created_product_id: UUID | None = None
    try:
        # Non-existent order raises 404 and MUST release the pending idempotency row for retry
        r_missing = _post_raw_webhook(
            client,
            "kuro-group",
            json.dumps(
                {
                    "flow_type": "order",
                    "reference_id": str(uuid4()),
                    "event_type": "payment.succeeded",
                    "idempotency_key": retry_key,
                }
            ).encode("utf-8"),
        )
        assert r_missing.status_code == 404

        with control_session() as conn:
            pending_row = (
                conn.execute(
                    text(
                        "SELECT status FROM public.payment_webhook_events "
                        "WHERE idempotency_key = :k"
                    ),
                    {"k": retry_key},
                )
                .mappings()
                .first()
            )
        assert pending_row is None, "Failed settlement must release pending idempotency key"

        # Create a real order, send payment.failed -> commission_cents MUST be 0 & status processed
        portal = client.get("/api/portal", headers={"X-Company-Slug": "kuro-group"}).json()
        branch_id = portal["branches"][0]["id"]
        product_id = portal["products"][0]["id"]
        created_branch_id = UUID(str(branch_id))
        created_product_id = UUID(str(product_id))
        order = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_id,
                "customer_name": "Failed Pay Buyer",
                "customer_email": "failed-buyer@example.test",
                "items": [{"product_id": product_id, "quantity": 1}],
            },
        ).json()
        created_order_id = UUID(str(order["order_id"]))

        failed_payload = json.dumps(
            {
                "flow_type": "order",
                "reference_id": order["order_id"],
                "intent_id": order["intent_id"],
                "event_type": "payment.failed",
                "idempotency_key": failed_key,
            }
        ).encode("utf-8")
        r_failed = _post_raw_webhook(client, "kuro-group", failed_payload)
        assert r_failed.status_code == 200, r_failed.text
        body = r_failed.json()
        assert body["payment_status"] == "failed"
        assert body["platform_commission_1pct_cents"] == 0

        # Verify persisted DB commission_cents is 0 and webhook event status is 'processed'
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        with company_session(ctx) as conn:
            persisted = (
                conn.execute(
                    text("SELECT commission_cents, payment_status FROM orders WHERE id = :oid"),
                    {"oid": created_order_id},
                )
                .mappings()
                .one()
            )
        assert int(persisted["commission_cents"]) == 0
        assert str(persisted["payment_status"]) == "failed"

        with control_session() as conn:
            evt = (
                conn.execute(
                    text(
                        "SELECT status FROM public.payment_webhook_events "
                        "WHERE idempotency_key = :k"
                    ),
                    {"k": failed_key},
                )
                .mappings()
                .one()
            )
        assert evt["status"] == "processed"

        # Duplicate replay of processed webhook still returns duplicate_ignored
        r_dup = _post_raw_webhook(client, "kuro-group", failed_payload)
        assert r_dup.status_code == 200, r_dup.text
        assert r_dup.json()["status"] == "duplicate_ignored"
    finally:
        if created_order_id is not None:
            ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM payment_ledger WHERE reference_id = :oid"),
                    {"oid": created_order_id},
                )
                conn.execute(
                    text("DELETE FROM order_items WHERE order_id = :oid"),
                    {"oid": created_order_id},
                )
                conn.execute(
                    text("DELETE FROM orders WHERE id = :oid"),
                    {"oid": created_order_id},
                )
                if created_product_id is not None:
                    conn.execute(
                        text("UPDATE products SET stock_qty = stock_qty + 1 WHERE id = :pid"),
                        {"pid": created_product_id},
                    )
                    if created_branch_id is not None:
                        conn.execute(
                            text(
                                "UPDATE branch_inventory SET stock_qty = stock_qty + 1 "
                                "WHERE branch_id = :bid AND product_id = :pid"
                            ),
                            {"bid": created_branch_id, "pid": created_product_id},
                        )
        with control_session() as conn:
            conn.execute(
                text(
                    "DELETE FROM public.payment_webhook_events WHERE idempotency_key IN (:k1, :k2)"
                ),
                {"k1": retry_key, "k2": failed_key},
            )
