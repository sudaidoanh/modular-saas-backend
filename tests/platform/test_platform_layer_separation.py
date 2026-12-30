from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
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
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.infrastructure.db.session import control_session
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

    assert len(platform_admin_router.router.routes) == 9
    assert len(company_billing_router.router.routes) == 4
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
