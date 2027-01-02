from __future__ import annotations

import json
from collections.abc import Iterable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.platform import wiring as platform_wiring
from app.platform.application.service import PlatformApplicationService
from app.platform.billing import wiring as billing_wiring
from app.platform.billing.application import (
    anniversary_billing_cli,
    monthly_close_cli,
    retention_worker_cli,
)
from app.platform.billing.application.service import (
    AnniversaryBillingApplicationService,
    MonthlyCloseApplicationService,
    RetentionWorkerApplicationService,
)
from app.platform.billing.domain.entities import (
    BillingCycleWindow,
    InvoiceTotals,
    RetentionWarningDecision,
)
from app.platform.billing.domain.rules import (
    calculate_commission_cents,
    calculate_signed_accrual,
    compute_anniversary_cycle_window,
    compute_invoice_totals,
    current_billing_month,
    evaluate_retention_countdown,
    first_day_of_next_month,
    resolve_invoice_total_due_cents,
)
from app.platform.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.platform.companies import wiring as companies_wiring
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.platform.payments import wiring as payments_wiring
from app.platform.payments.application.use_cases import UnifiedPaymentWebhookUseCase
from app.platform.payments.infrastructure.repository import SqlAlchemyPaymentWebhookRepository
from app.platform.plans import wiring as plans_wiring
from app.platform.plans.domain.rules import (
    calculate_plan_bundle_total_cents,
    calculate_plan_module_price,
    validate_plan_update_fields,
)
from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.platform.support import wiring as support_wiring
from app.platform.support.application.service import PlatformSupportApplicationService
from app.shared_kernel.domain.constants import ModuleKey, Role
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    AuthorizationError,
    InvalidWebhookSignatureError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.ports import MailPort, TransactionHandle
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext, MembershipClaim

# ── Shared Fakes (Zero DB / Zero Redis / Zero FastAPI) ────────────────────────


def _make_ctx(slug: str = "acme-demo") -> CompanyContext:
    return CompanyContext(
        company_id=uuid4(),
        slug=slug,
        name="Acme Demo",
        industry="retail",
        schema_name=f"company_{slug.replace('-', '_')}",
        plan_code="growth",
        max_branches=10,
        enabled_modules=frozenset({ModuleKey.BLOG, ModuleKey.COMMERCE, ModuleKey.ACCOUNTING}),
        owner_email="owner@acme.test",
    )


def _make_platform_admin(email: str = "admin@platform.test") -> AuthPrincipal:
    return AuthPrincipal(
        user_id=uuid4(),
        email=email,
        full_name="Platform Admin",
        is_platform_admin=True,
        memberships={},
    )


class _FakeMail:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, Any]] = []

    def send_email(
        self,
        to_email: str,
        subject: str,
        body_text: str,
        html_body: str | None = None,
    ) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("SMTP unavailable")
        record = {"to": to_email, "subject": subject, "body": body_text, "html": html_body}
        self.sent.append(record)
        return {"delivered": True, "to": to_email}


class _FakeGateway:
    def __init__(self, *, valid: bool = True) -> None:
        self.valid = valid

    def sign_webhook_payload(self, raw_body: bytes) -> str:
        return f"sig_{len(raw_body):016d}_abcdef1234567890"

    def verify_webhook_signature(self, raw_body: bytes, signature: str) -> bool:
        _ = raw_body, signature
        return self.valid


class _FakeRequestContext:
    def __init__(self, request_id: str | None = "req-pure-001") -> None:
        self._req_id = request_id

    def get_request_id(self) -> str | None:
        return self._req_id

    def get_company_slug(self) -> str | None:
        return None

    def get_actor_email(self) -> str | None:
        return None

    def sanitize_or_generate_request_id(self, raw: str | None) -> str:
        return raw or "req-gen"

    def bind_request_context(
        self,
        *,
        request_id: str | None = None,
        company_slug: str | None = None,
        actor_email: str | None = None,
    ) -> AbstractContextManager[str]:
        _ = company_slug, actor_email
        return nullcontext(request_id or "req-bound")


class _FakeNotificationHub:
    def __init__(self) -> None:
        self.platform_events: list[dict[str, Any]] = []
        self.tenant_events: list[dict[str, Any]] = []
        self.marked_channels: list[str] = []

    def publish(
        self,
        channel: str,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        evt = {
            "channel": channel,
            "event_type": event_type,
            "title": title,
            "message": message,
            "severity": severity,
            "metadata": metadata,
            "target_user_ids": list(target_user_ids) if target_user_ids is not None else None,
            "exclude_roles": list(exclude_roles) if exclude_roles is not None else None,
        }
        return evt

    def publish_platform(
        self,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        evt = self.publish(
            "platform",
            event_type,
            title,
            message,
            severity=severity,
            metadata=metadata,
            target_user_ids=target_user_ids,
            exclude_roles=exclude_roles,
        )
        self.platform_events.append(evt)
        return evt

    def publish_tenant(
        self,
        company_slug: str,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        evt = self.publish(
            f"tenant:{company_slug}",
            event_type,
            title,
            message,
            severity=severity,
            metadata=metadata,
            target_user_ids=target_user_ids,
            exclude_roles=exclude_roles,
        )
        self.tenant_events.append(evt)
        return evt

    def list_notifications(
        self,
        channel: str,
        limit: int = 30,
        *,
        user_id: str | None = None,
        role: str | None = None,
    ) -> list[dict[str, Any]]:
        _ = channel, limit, user_id, role
        return [{"id": "n-1", "title": "Ping"}]

    def mark_all_read(self, channel: str) -> int:
        self.marked_channels.append(channel)
        return 3

    def unread_count(
        self,
        channel: str,
        *,
        user_id: str | None = None,
        role: str | None = None,
    ) -> int:
        _ = channel, user_id, role
        return 2

    def connection_stats(self) -> dict[str, int]:
        return {"platform": 1, "tenant": 4}

    def evict_user(
        self,
        user_id: str,
        code: int = 4401,
        reason: str = "Session expired or revoked",
    ) -> int:
        _ = user_id, code, reason
        return 0

    def update_user_expiry(self, user_id: str, expires_at: datetime | None) -> int:
        _ = user_id, expires_at
        return 0

    def get_pubsub_status(self) -> dict[str, Any]:
        return {"enabled": False}


# ── 1. Plans Pure Domain Rules ────────────────────────────────────────────────


def test_plans_domain_pricing_and_validation_rules() -> None:
    assert calculate_plan_module_price(4900, 0) == 4900
    assert calculate_plan_module_price(4900, 15) == 4165
    assert calculate_plan_module_price(4900, 30) == 3430
    assert calculate_plan_module_price(4900, 30, is_default_free=True) == 0

    # Strict int/non-bool and bounds checks
    bad_prices: list[Any] = [-1, True, False, "100"]
    for bad_price in bad_prices:
        with pytest.raises(ValidationError):
            calculate_plan_module_price(bad_price, 10)
    bad_discounts: list[Any] = [-1, 91, True, False]
    for bad_discount in bad_discounts:
        with pytest.raises(ValidationError):
            calculate_plan_module_price(4900, bad_discount)

    # Bundle total: Growth ($99) + free Blog ($0) + Commerce ($49 * 0.85 = $41.65)
    total = calculate_plan_bundle_total_cents(9900, [(0, True), (4900, False)], discount_pct=15)
    assert total == 9900 + 4165

    updates = validate_plan_update_fields(
        {
            "monthly_price_cents": 12900,
            "max_branches": 15,
            "module_discount_pct": 20,
            "description": "  Updated Growth Tier  ",
        }
    )
    assert updates == {
        "monthly_price_cents": 12900,
        "max_branches": 15,
        "module_discount_pct": 20,
        "description": "Updated Growth Tier",
    }

    with pytest.raises(ValidationError):
        validate_plan_update_fields({"monthly_price_cents": True})
    with pytest.raises(ValidationError):
        validate_plan_update_fields({"max_branches": 0})
    with pytest.raises(ValidationError):
        validate_plan_update_fields({"module_discount_pct": 95})
    with pytest.raises(ValidationError):
        validate_plan_update_fields({"description": "   "})


# ── 2. Billing Pure Domain Entities, Rules, Services & CLI Wiring ─────────────


def test_billing_domain_commission_totals_anniversary_and_retention_rules() -> None:
    assert calculate_commission_cents(100_000) == 1_000
    assert calculate_commission_cents(12345, 100) == 123
    assert calculate_commission_cents(0) == 0

    bad_amounts: list[Any] = [-10, True, False]
    for bad_amount in bad_amounts:
        with pytest.raises(ValidationError):
            calculate_commission_cents(bad_amount)
    bad_bps_values: list[Any] = [-1, 10_001, True]
    for bad_bps in bad_bps_values:
        with pytest.raises(ValidationError):
            calculate_commission_cents(1000, bad_bps)

    assert calculate_signed_accrual("sale", 50_000) == (50_000, 500)
    assert calculate_signed_accrual("refund_reversal", 20_000) == (-20_000, -200)
    with pytest.raises(ValidationError):
        calculate_signed_accrual("bogus", 1000)

    totals = compute_invoice_totals(
        plan_fee_cents=9900,
        modules_fee_cents=4165,
        gross_sales_cents=250_000,
        refunds_cents=50_000,
    )
    assert totals == InvoiceTotals(
        plan_fee_cents=9900,
        modules_fee_cents=4165,
        gross_sales_cents=250_000,
        refunds_cents=50_000,
        net_sales_cents=200_000,
        commission_rate_bps=100,
        commission_due_cents=2_000,
        total_due_cents=16_065,
    )
    # Refunds exceeding gross clamp net_sales to 0
    clamped = compute_invoice_totals(
        plan_fee_cents=2900,
        modules_fee_cents=0,
        gross_sales_cents=1000,
        refunds_cents=5000,
    )
    assert clamped.net_sales_cents == 0
    assert clamped.commission_due_cents == 0
    assert clamped.total_due_cents == 2900

    assert (
        resolve_invoice_total_due_cents(
            plan_fee_cents=2900,
            modules_fee_cents=1000,
            commission_due_cents=100,
            stored_total_due_cents=0,
        )
        == 4000
    )
    assert (
        resolve_invoice_total_due_cents(
            plan_fee_cents=2900,
            modules_fee_cents=1000,
            commission_due_cents=100,
            stored_total_due_cents=4500,
        )
        == 4500
    )

    assert current_billing_month(datetime(2026, 5, 14, 10, 0, tzinfo=UTC)) == "2026-05"
    assert first_day_of_next_month("2026-12") == date(2027, 1, 1)
    assert first_day_of_next_month("2026-04") == date(2026, 5, 1)
    with pytest.raises(ValidationError):
        first_day_of_next_month("2026-13")

    # Anniversary cycle clamps Jan 31 -> Feb 28 -> Mar 31 cleanly
    cycle = compute_anniversary_cycle_window(
        datetime(2026, 2, 28, 9, 0, tzinfo=UTC),
        billing_anchor_day=31,
    )
    assert isinstance(cycle, BillingCycleWindow)
    assert cycle.period_start == datetime(2026, 1, 31, 9, 0, tzinfo=UTC)
    assert cycle.period_end == datetime(2026, 2, 28, 9, 0, tzinfo=UTC)
    assert cycle.next_billing_at == datetime(2026, 3, 31, 9, 0, tzinfo=UTC)
    assert cycle.billing_month == "2026-02"
    assert cycle.due_date == date(2026, 2, 28)

    # 7-day retention warning window & non-negative countdown
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    far = evaluate_retention_countdown(now + timedelta(days=10), now=now)
    assert far == RetentionWarningDecision(
        days_remaining=10, in_warning_window=False, is_expired=False
    )
    warn = evaluate_retention_countdown(now + timedelta(days=6, hours=2), now=now)
    assert warn == RetentionWarningDecision(
        days_remaining=7, in_warning_window=True, is_expired=False
    )
    expired = evaluate_retention_countdown(now - timedelta(hours=3), now=now)
    assert expired == RetentionWarningDecision(
        days_remaining=0, in_warning_window=False, is_expired=True
    )
    with pytest.raises(ValidationError):
        evaluate_retention_countdown(now + timedelta(days=1), now=now, warning_days=0)


class _FakeBillingRepo:
    def __init__(self, *, fail_slug: str | None = None) -> None:
        self.fail_slug = fail_slug
        self.generated: list[tuple[UUID, str, str | None]] = []

    def record_commission_accrual(
        self,
        company_id: UUID,
        branch_id: UUID,
        branch_name: str,
        order_id: UUID,
        order_number: str,
        entry_type: str,
        gross_amount_cents: int,
        billing_month: str | None = None,
    ) -> dict[str, Any]:
        _ = (
            company_id,
            branch_id,
            branch_name,
            order_id,
            order_number,
            entry_type,
            gross_amount_cents,
            billing_month,
        )
        return {}

    def generate_monthly_invoice(
        self, company_id: UUID, company_slug: str, billing_month: str | None = None
    ) -> dict[str, Any]:
        if company_slug == self.fail_slug:
            raise ValidationError("already paid")
        self.generated.append((company_id, company_slug, billing_month))
        return {
            "id": str(uuid4()),
            "company_id": str(company_id),
            "company_slug": company_slug,
            "billing_month": billing_month,
        }

    def get_invoice(
        self, invoice_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any]:
        _ = invoice_id, conn
        return {}

    def list_company_invoices(self, company_id: UUID) -> list[dict[str, Any]]:
        _ = company_id
        return []

    def list_all_invoices(self, *, limit: int = 50) -> list[dict[str, Any]]:
        _ = limit
        return []

    def list_company_billing(self, company_id: UUID) -> dict[str, Any]:
        _ = company_id
        return {}

    def mark_invoice_paid(self, invoice_id: UUID, idempotency_key: str) -> dict[str, Any]:
        _ = invoice_id, idempotency_key
        return {}

    def mark_overdue_invoices(self, as_of_date: date | None = None) -> list[dict[str, Any]]:
        _ = as_of_date
        return []

    def render_printable_invoice_html(
        self, invoice: dict[str, Any], company_name: str, company_slug: str
    ) -> str:
        _ = invoice, company_name, company_slug
        return ""

    def platform_revenue_summary(self) -> dict[str, Any]:
        return {}


class _FakeOwnerBillingRepo:
    def __init__(self) -> None:
        self.calls: list[tuple[datetime | None, MailPort | None]] = []

    def run_anniversary_billing(
        self, as_of: datetime | None = None, mail: MailPort | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append((as_of, mail))
        return [{"invoice_number": "INV-ANV-DEMO-202605"}]


class _FakeOwnerRetentionRepo:
    def __init__(self) -> None:
        self.calls: list[tuple[datetime | None, MailPort | None]] = []

    def run_retention_sweep(
        self, as_of: datetime | None = None, mail: MailPort | None = None
    ) -> dict[str, Any]:
        self.calls.append((as_of, mail))
        return {"warnings_sent_count": 1, "modules_purged_count": 0, "companies_purged_count": 0}


def test_billing_application_services_and_cli_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    c1, c2 = uuid4(), uuid4()
    billing_repo = _FakeBillingRepo(fail_slug="paid-co")
    monthly_svc = MonthlyCloseApplicationService(
        billing_repo,
        list_companies=lambda: [
            {"id": str(c1), "slug": "demo-co"},
            {"id": c2, "slug": "paid-co"},
        ],
    )
    issued = monthly_svc.close_month_for_all_companies("2026-04")
    assert len(issued) == 1
    assert issued[0]["company_slug"] == "demo-co"
    assert billing_repo.generated == [(c1, "demo-co", "2026-04")]

    # Anniversary & retention services respect explicit mail=None vs use_default_mail=True
    default_mail = _FakeMail()
    explicit_mail = _FakeMail()
    owner_billing_repo = _FakeOwnerBillingRepo()
    owner_retention_repo = _FakeOwnerRetentionRepo()
    ann_svc = AnniversaryBillingApplicationService(owner_billing_repo, default_mail=default_mail)
    ret_svc = RetentionWorkerApplicationService(owner_retention_repo, default_mail=default_mail)
    ts = datetime(2026, 5, 1, 0, 0, tzinfo=UTC)

    assert ann_svc.run_cycle(as_of=ts, mail=None, use_default_mail=False) == [
        {"invoice_number": "INV-ANV-DEMO-202605"}
    ]
    assert owner_billing_repo.calls[-1][0] == ts
    assert owner_billing_repo.calls[-1][1] is None
    ann_svc.run_cycle(as_of=ts, mail=None, use_default_mail=True)
    assert owner_billing_repo.calls[-1][1] is default_mail
    ann_svc.run_cycle(as_of=ts, mail=explicit_mail, use_default_mail=True)
    assert owner_billing_repo.calls[-1][1] is explicit_mail

    ret_svc.run_sweep(as_of=ts, mail=None, use_default_mail=False)
    assert owner_retention_repo.calls[-1][0] == ts
    assert owner_retention_repo.calls[-1][1] is None
    ret_svc.run_sweep(as_of=ts, mail=None, use_default_mail=True)
    assert owner_retention_repo.calls[-1][1] is default_mail

    # CLI entrypoints delegate cleanly via wiring factories
    monkeypatch.setattr(monthly_close_cli, "build_monthly_close_service", lambda: monthly_svc)
    monkeypatch.setattr(
        anniversary_billing_cli, "build_anniversary_billing_service", lambda: ann_svc
    )
    monkeypatch.setattr(retention_worker_cli, "build_retention_worker_service", lambda: ret_svc)

    assert len(monthly_close_cli.run_monthly_commission_close("2026-04")) == 1
    assert len(anniversary_billing_cli.run_anniversary_billing_cycle(as_of=ts)) == 1
    assert owner_billing_repo.calls[-1] == (ts, None)
    assert retention_worker_cli.run_retention_cleanup_cycle(as_of=ts)["warnings_sent_count"] == 1
    assert owner_retention_repo.calls[-1] == (ts, None)


# ── 3. UnifiedPaymentWebhookUseCase Pure Fake-Port Tests ──────────────────────


class _FakePaymentRepo:
    def __init__(self, *, raise_on_order: Exception | None = None) -> None:
        self.keys: dict[str, str] = {}
        self.released: list[str] = []
        self.processed: list[str] = []
        self.raise_on_order = raise_on_order

    def record_idempotency_key(
        self,
        idempotency_key: str,
        company_id: UUID,
        flow_type: str,
        reference_id: UUID,
        event_type: str,
    ) -> bool:
        _ = company_id, flow_type, reference_id, event_type
        if idempotency_key in self.keys:
            return False
        self.keys[idempotency_key] = "pending"
        return True

    def mark_idempotency_processed(self, idempotency_key: str) -> None:
        self.keys[idempotency_key] = "processed"
        self.processed.append(idempotency_key)

    def release_idempotency_key(self, idempotency_key: str) -> None:
        self.keys.pop(idempotency_key, None)
        self.released.append(idempotency_key)

    def record_payment_ledger_entry(
        self,
        ctx: CompanyContext,
        *,
        flow_type: str,
        reference_id: UUID,
        intent_id: str,
        event_type: str,
        amount_cents: int,
        idempotency_key: str,
        status: str,
        branch_id: UUID | None = None,
        currency: str = "USD",
        provider: str = "sandbox_hmac",
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = (
            ctx,
            flow_type,
            reference_id,
            intent_id,
            event_type,
            amount_cents,
            idempotency_key,
            status,
            branch_id,
            currency,
            provider,
            request_id,
            conn,
        )
        return {}

    def list_ledger_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, request_id, limit, conn
        return []

    def settle_order_transaction(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        _ = ctx, intent_id, idempotency_key
        if self.raise_on_order is not None:
            raise self.raise_on_order
        return {
            "order_id": str(order_id),
            "order_number": "ORD-1001",
            "branch_name": "HQ",
            "customer_email": "buyer@acme.test",
            "currency": "USD",
            "ledger_amount": 10_000,
            "payment_status": "paid" if event_type == "payment.succeeded" else "refunded",
            "platform_commission_1pct_cents": 100,
            "commission_accrual": {"commission_cents": 100},
        }

    def settle_commission_invoice_transaction(
        self,
        ctx: CompanyContext,
        invoice_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        _ = ctx, intent_id, idempotency_key
        if event_type != "payment.succeeded":
            return {"status": "failed", "invoice_id": str(invoice_id)}
        return {
            "status": "processed",
            "due_cents": 15_000,
            "invoice": {
                "id": str(invoice_id),
                "invoice_number": "INV-1PCT-ACME-202604",
                "billing_month": "2026-04",
                "plan_fee_cents": 9900,
                "modules_fee_cents": 4100,
                "net_sales_cents": 100_000,
                "commission_due_cents": 1_000,
            },
        }

    def settle_subscription_transaction(
        self,
        ctx: CompanyContext,
        reference_id: UUID,
        plan_code: str,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        _ = ctx, reference_id, intent_id, idempotency_key
        if event_type != "payment.succeeded":
            return {"status": "failed", "plan_code": plan_code}
        return {
            "status": "processed",
            "amount": 24_900,
            "plan": {
                "code": plan_code,
                "name": "Enterprise",
                "max_branches": 50,
                "included_modules": ["blog"],
            },
        }

    def settle_lookup_transaction(
        self,
        ctx: CompanyContext,
        lookup_order_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        _ = ctx, intent_id, event_type, idempotency_key
        return {
            "status": "processed",
            "flow_type": "lookup",
            "lookup_order_id": str(lookup_order_id),
            "payment_status": "paid",
            "unlocked_record": {"code": "CERT-001"},
        }


def test_payment_webhook_use_case_all_four_flows_and_guards() -> None:
    ctx = _make_ctx()
    repo = _FakePaymentRepo()
    mail = _FakeMail()
    hub = _FakeNotificationHub()
    req_ctx = _FakeRequestContext("req-pay-99")
    uc = UnifiedPaymentWebhookUseCase(_FakeGateway(valid=True), mail, repo, req_ctx, hub)

    # Invalid signature rejected before JSON parse
    bad_sig_uc = UnifiedPaymentWebhookUseCase(_FakeGateway(valid=False), mail, repo, req_ctx, hub)
    with pytest.raises(InvalidWebhookSignatureError):
        bad_sig_uc.execute(ctx, b"{}", "bad")

    # Malformed JSON & non-object payload -> ValidationError
    with pytest.raises(ValidationError):
        uc.execute(ctx, b"{bad", "sig")
    with pytest.raises(ValidationError):
        uc.execute(ctx, b"[]", "sig")

    # 1. Order succeeded + duplicate replay
    order_ref = str(uuid4())
    order_body = json.dumps(
        {
            "flow_type": "order",
            "reference_id": order_ref,
            "event_type": "payment.succeeded",
            "idempotency_key": "k-order-1",
        }
    ).encode("utf-8")
    res_order = uc.execute(ctx, order_body, "sig")
    assert res_order["status"] == "processed"
    assert res_order["request_id"] == "req-pay-99"
    assert len(mail.sent) == 1
    assert hub.tenant_events[-1]["event_type"] == "order.paid"

    dup = uc.execute(ctx, order_body, "sig")
    assert dup["status"] == "duplicate_ignored"
    assert dup["request_id"] == "req-pay-99"

    # Order refund emits order.refunded warning notification
    refund_body = json.dumps(
        {
            "flow_type": "order",
            "reference_id": order_ref,
            "event_type": "payment.refunded",
            "idempotency_key": "k-order-refund-1",
        }
    ).encode("utf-8")
    res_refund = uc.execute(ctx, refund_body, "sig")
    assert res_refund["payment_status"] == "refunded"
    assert hub.tenant_events[-1]["event_type"] == "order.refunded"

    # 2. Commission invoice flow
    inv_body = json.dumps(
        {
            "flow_type": "commission_invoice",
            "reference_id": str(uuid4()),
            "event_type": "payment.succeeded",
            "idempotency_key": "k-comm-1",
        }
    ).encode("utf-8")
    res_inv = uc.execute(ctx, inv_body, "sig")
    assert res_inv["status"] == "processed"
    assert res_inv["due_cents"] == 15_000

    # 3. Subscription flow
    sub_body = json.dumps(
        {
            "flow_type": "subscription",
            "reference_id": str(uuid4()),
            "plan_code": "enterprise",
            "event_type": "payment.succeeded",
            "idempotency_key": "k-sub-1",
        }
    ).encode("utf-8")
    res_sub = uc.execute(ctx, sub_body, "sig")
    assert res_sub["status"] == "processed"
    assert res_sub["plan"]["code"] == "enterprise"

    # 4. Lookup flow
    lkp_body = json.dumps(
        {
            "flow_type": "lookup",
            "reference_id": str(uuid4()),
            "event_type": "payment.succeeded",
            "idempotency_key": "k-lkp-1",
        }
    ).encode("utf-8")
    res_lkp = uc.execute(ctx, lkp_body, "sig")
    assert res_lkp["status"] == "processed"
    assert res_lkp["unlocked_record"]["code"] == "CERT-001"

    # Settlement error releases idempotency key so webhook can retry
    err_repo = _FakePaymentRepo(raise_on_order=NotFoundError("Order missing"))
    err_uc = UnifiedPaymentWebhookUseCase(_FakeGateway(valid=True), mail, err_repo, req_ctx, hub)
    retry_body = json.dumps(
        {
            "flow_type": "order",
            "reference_id": str(uuid4()),
            "event_type": "payment.succeeded",
            "idempotency_key": "k-retry-1",
        }
    ).encode("utf-8")
    with pytest.raises(NotFoundError):
        err_uc.execute(ctx, retry_body, "sig")
    assert err_repo.released == ["k-retry-1"]


# ── 4. PlatformSupportApplicationService Pure Fake-Port Tests ─────────────────


class _FakeSupportRepo:
    def __init__(self, admin_id: UUID) -> None:
        self.admin_id = admin_id

    def list_platform_contacts(self, *, current_user_id: UUID) -> list[dict[str, Any]]:
        return [{"user_id": str(current_user_id), "email": "admin@platform.test"}]

    def get_platform_admin(self, target_user_id: UUID) -> dict[str, Any] | None:
        if target_user_id != self.admin_id:
            return None
        return {
            "user_id": str(self.admin_id),
            "email": "peer@platform.test",
            "full_name": "Peer Admin",
        }

    def list_platform_messages(
        self, *, room_key: str, page: int = 1, page_size: int = 50
    ) -> tuple[list[dict[str, Any]], int]:
        _ = room_key, page, page_size
        return [], 0

    def create_platform_message(
        self,
        *,
        principal: AuthPrincipal,
        room_key: str,
        recipient_user_id: UUID | None,
        body: str,
    ) -> dict[str, Any]:
        return {
            "id": str(uuid4()),
            "room_key": room_key,
            "sender_user_id": str(principal.user_id),
            "sender_email": principal.email,
            "recipient_user_id": str(recipient_user_id) if recipient_user_id else None,
            "body": body,
        }

    def list_tickets(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        company_slug: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = status, priority, company_slug, q, page, page_size
        return [], 0

    def list_company_tickets(
        self,
        company_id: UUID,
        *,
        status: str | None = None,
        priority: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = company_id, status, priority, page, page_size
        return [], 0

    def get_kanban_board(
        self,
        *,
        current_user_id: UUID,
        priority: str | None = None,
        company_slug: str | None = None,
        assignee_user_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        _ = current_user_id, priority, company_slug, assignee_user_id, q
        return {"columns": {}, "total": 0}

    def get_ticket_detail(
        self, ticket_id: UUID, *, company_id: UUID | None = None
    ) -> dict[str, Any]:
        _ = company_id
        return {"ticket": {"id": str(ticket_id)}, "messages": []}

    def create_company_ticket(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        subject: str,
        description: str,
        category: str,
        priority: str,
        module_code: str,
    ) -> dict[str, Any]:
        _ = ctx, principal, subject, description, category, priority, module_code
        return {}

    def update_ticket(
        self,
        ticket_id: UUID,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_provided: bool = False,
        assignee_user_id: UUID | None = None,
        assignee_email: str | None = None,
        assignee_name: str | None = None,
        resolution_summary: str | None = None,
        expected_version_lock: int | None = None,
    ) -> dict[str, Any]:
        _ = assignee_provided, assignee_user_id, assignee_name, resolution_summary
        return {
            "id": str(ticket_id),
            "ticket_number": "TKT-ABCD1234",
            "company_slug": "acme-demo",
            "company_name": "Acme Demo",
            "status": status or "investigating",
            "priority": priority or "high",
            "assignee_email": assignee_email,
            "version_lock": (expected_version_lock or 1) + 1,
        }

    def append_ticket_message(
        self,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
        sender_realm: str = "platform",
        company_id: UUID | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        _ = sender_realm, company_id
        return (
            {
                "id": str(ticket_id),
                "ticket_number": "TKT-ABCD1234",
                "company_slug": "acme-demo",
            },
            {"id": str(uuid4()), "body": body, "sender_email": principal.email},
        )

    def append_platform_ticket_message(
        self, ticket_id: UUID, *, principal: AuthPrincipal, body: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.append_ticket_message(ticket_id, principal=principal, body=body)

    def count_open_tickets(self, *, company_id: UUID | None = None) -> int:
        _ = company_id
        return 0


def test_platform_support_service_pure_fake_ports() -> None:
    admin = _make_platform_admin()
    peer_id = uuid4()
    hub = _FakeNotificationHub()
    svc = PlatformSupportApplicationService(_FakeSupportRepo(peer_id), hub)

    # Unknown DM recipient raises NotFoundError
    with pytest.raises(NotFoundError):
        svc.send_message(admin, room_key="dm:x", recipient_user_id=uuid4(), body="Hello")

    # DM targets sender + recipient
    msg = svc.send_message(admin, room_key="dm:pair", recipient_user_id=peer_id, body="Ping")
    assert msg["body"] == "Ping"
    assert set(hub.platform_events[-1]["target_user_ids"]) == {str(admin.user_id), str(peer_id)}

    # Ticket update notifies both tenant (excluding maintenance_tech) and platform
    t_id = uuid4()
    updated = svc.update_ticket(
        admin,
        t_id,
        status="resolved",
        assignee_provided=True,
        assignee_user_id=peer_id,
        version_lock=1,
    )
    assert updated["status"] == "resolved"
    assert hub.tenant_events[-1]["event_type"] == "support.ticket_updated"
    assert hub.tenant_events[-1]["exclude_roles"] == [Role.MAINTENANCE_TECH.value]
    assert hub.platform_events[-1]["severity"] == "success"

    # Reply notifies tenant
    reply = svc.reply_to_ticket(admin, t_id, body="Issue fixed")
    assert reply["body"] == "Issue fixed"
    assert hub.tenant_events[-1]["event_type"] == "support.ticket_reply"


# ── 5. PlatformApplicationService Pure Fake-Port Tests ────────────────────────


class _FakeSettings:
    def __init__(self, *, environment: str = "development") -> None:
        self.environment = environment
        self.rate_limit_enabled = True
        self.login_rate_limit_max = 10
        self.otp_rate_limit_max = 5
        self.otp_max_failed_attempts = 5
        self.allow_sandbox_otp_hint = True
        self.aws_jwt_secret_name = "jwt"
        self.mailpit_ui_url = "http://localhost:8025"
        self.cache_ttl_company_seconds = 60
        self.cache_ttl_principal_seconds = 60
        self.cache_ttl_workspace_seconds = 60
        self.cache_ttl_portal_seconds = 60
        self.cloud_provider = "local"
        self.queue_backend = "local"
        self.jwt_expire_minutes = 60


class _FakeMigrations:
    def get_migration_status(self) -> dict[str, Any]:
        return {"control": "head"}

    def run_control_migrations(self) -> dict[str, Any]:
        return {"applied": ["control@head"]}

    def run_all_migrations(self, *, acquire_lock: bool = True) -> dict[str, Any]:
        _ = acquire_lock
        return {"applied": ["all"]}


class _FakeOutboxQueue:
    def enqueue(
        self, company_slug: str, event_id: str | None = None, *, request_id: str | None = None
    ) -> str:
        _ = company_slug, event_id, request_id
        return "m-1"

    def dispatch_if_enabled(
        self, company_slug: str, event_id: str | None = None, *, request_id: str | None = None
    ) -> str | None:
        _ = company_slug, event_id, request_id
        return None

    def get_metrics(self, include_company_details: bool = False) -> dict[str, Any]:
        return {"backend": "fake", "details": include_company_details}


class _FakeTokens:
    def __init__(self, principal: AuthPrincipal) -> None:
        self._principal = principal

    def create_access_token(self, principal: AuthPrincipal) -> str:
        _ = principal
        return "tok"

    def decode_access_token(self, token: str) -> AuthPrincipal:
        if token != "valid-tok":
            raise AuthenticationError("Bad token")
        return self._principal

    def create_customer_portal_token(
        self, company_slug: str, email: str, expire_minutes: int = 60
    ) -> str:
        _ = company_slug, email, expire_minutes
        return "portal-tok"

    def decode_customer_portal_token(self, token: str) -> tuple[str, str]:
        _ = token
        return ("acme-demo", "buyer@acme.test")


class _FakePrincipals:
    def __init__(self, principal: AuthPrincipal | None) -> None:
        self._principal = principal

    def load_principal(self, user_id: UUID) -> AuthPrincipal | None:
        if self._principal is not None and self._principal.user_id == user_id:
            return self._principal
        return None


def test_platform_application_service_pure_fake_ports() -> None:
    admin = _make_platform_admin()
    hub = _FakeNotificationHub()
    svc = PlatformApplicationService(
        settings=_FakeSettings(environment="production"),
        migrations=_FakeMigrations(),
        outbox_queue=_FakeOutboxQueue(),
        notification_hub=hub,
        token_service=_FakeTokens(admin),
        principals=_FakePrincipals(admin),
        payment_gateway=_FakeGateway(),
        mail=_FakeMail(),
    )

    assert svc.get_migrations_status() == {"control": "head"}
    assert svc.run_migrations() == {"applied": ["control@head"]}
    assert svc.get_outbox_queue_telemetry() == {
        "backend": "fake",
        "details": False,
        "connections": {"platform": 1, "tenant": 4},
    }
    assert svc.list_platform_notifications()["unread_count"] == 2
    assert svc.mark_platform_notifications_read() == {"marked_read": 3}
    assert hub.marked_channels == ["platform"]

    # WS auth checks: missing token, valid platform admin, non-platform tenant rejected
    with pytest.raises(AuthenticationError):
        svc.authenticate_ws_principal("   ")
    assert svc.authenticate_ws_principal("valid-tok") == admin

    tenant_user = AuthPrincipal(
        user_id=uuid4(),
        email="owner@acme.test",
        full_name="Tenant Owner",
        is_platform_admin=False,
        memberships={"acme-demo": MembershipClaim(role=Role.COMPANY_OWNER)},
    )
    tenant_svc = PlatformApplicationService(
        settings=_FakeSettings(),
        migrations=_FakeMigrations(),
        outbox_queue=_FakeOutboxQueue(),
        notification_hub=hub,
        token_service=_FakeTokens(tenant_user),
        principals=_FakePrincipals(tenant_user),
        payment_gateway=_FakeGateway(),
        mail=_FakeMail(),
    )
    with pytest.raises(AuthorizationError):
        tenant_svc.authenticate_ws_principal("valid-tok")

    # Sandbox simulation blocked in production via injected AppSettingsPort
    with pytest.raises(AuthorizationError, match="disabled in production"):
        svc.simulate_payment(_make_ctx(), {"flow_type": "order"})


# ── 6. Fail-Closed TransactionHandle Rejection & Wiring Exports ───────────────


def test_platform_repositories_reject_bogus_transaction_handle_fail_closed() -> None:
    bogus: Any = SimpleNamespace(info={})
    ctx = _make_ctx()
    now = datetime.now(UTC)

    plan_repo = SqlAlchemyPlanRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        plan_repo.list_plans(conn=bogus)
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        plan_repo.get_plan("starter", conn=bogus)

    company_repo = SqlAlchemyCompanyRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        company_repo.get_companies_by_ids([], conn=bogus)
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        company_repo.lock_and_verify_company_purge(uuid4(), now, conn=bogus)

    billing_repo = SqlAlchemyBillingRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        billing_repo.get_invoice(uuid4(), conn=bogus)

    payment_repo = SqlAlchemyPaymentWebhookRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        payment_repo.list_ledger_by_request_id(ctx, "", conn=bogus)


def test_platform_wiring_modules_export_explicit_factories() -> None:
    assert platform_wiring.__all__ == ["build_platform_service"]
    assert plans_wiring.__all__ == ["get_plan_repository_port"]
    assert companies_wiring.__all__ == ["get_company_repository_port"]
    assert set(billing_wiring.__all__) == {
        "build_anniversary_billing_service",
        "build_monthly_close_service",
        "build_retention_worker_service",
        "get_billing_repository_port",
        "get_owner_billing_repository_port",
        "get_owner_retention_repository_port",
    }
    assert set(payments_wiring.__all__) == {
        "build_payment_webhook_use_case",
        "get_payment_webhook_repository_port",
    }
    assert set(support_wiring.__all__) == {
        "build_platform_support_service",
        "get_platform_support_repository_port",
    }
