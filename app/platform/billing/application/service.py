from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from app.platform.billing.domain.ports import (
    BillingRepositoryPort,
    OwnerBillingRepositoryPort,
    OwnerRetentionRepositoryPort,
)
from app.platform.billing.domain.rules import current_billing_month, first_day_of_next_month
from app.platform.companies import public as companies_public
from app.shared_kernel.domain.ports import MailPort


class MonthlyCloseApplicationService:
    """Port-driven orchestrator for 1st-of-month 1% GMV commission invoice generation."""

    def __init__(
        self,
        billing_repo: BillingRepositoryPort,
        *,
        list_companies: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._billing_repo = billing_repo
        self._list_companies = (
            list_companies
            if list_companies is not None
            else companies_public.list_companies_with_subscriptions
        )

    def close_month_for_all_companies(
        self, billing_month: str | None = None
    ) -> list[dict[str, object]]:
        month = billing_month or current_billing_month()
        first_day_of_next_month(month)
        companies = self._list_companies()
        issued: list[dict[str, object]] = []
        for company in companies:
            try:
                raw_id = company["id"]
                cid = raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
                inv = self._billing_repo.generate_monthly_invoice(
                    company_id=cid,
                    company_slug=str(company["slug"]),
                    billing_month=month,
                )
                issued.append(inv)
            except Exception as exc:
                print(f"[monthly-billing] skipped {company['slug']}: {exc}", flush=True)
        return issued


class AnniversaryBillingApplicationService:
    """Port-driven orchestrator for DB-owner anniversary monthly billing sweeps."""

    def __init__(
        self,
        owner_billing_repo: OwnerBillingRepositoryPort,
        *,
        default_mail: MailPort | None = None,
    ) -> None:
        self._repo = owner_billing_repo
        self._default_mail = default_mail

    def run_cycle(
        self,
        *,
        as_of: datetime | None = None,
        mail: MailPort | None = None,
        use_default_mail: bool = False,
    ) -> list[dict[str, Any]]:
        effective_mail = (
            mail if mail is not None else (self._default_mail if use_default_mail else None)
        )
        return self._repo.run_anniversary_billing(as_of=as_of, mail=effective_mail)


class RetentionWorkerApplicationService:
    """Port-driven orchestrator for 7-day retention warning emails and expired purges."""

    def __init__(
        self,
        owner_retention_repo: OwnerRetentionRepositoryPort,
        *,
        default_mail: MailPort | None = None,
    ) -> None:
        self._repo = owner_retention_repo
        self._default_mail = default_mail

    def run_sweep(
        self,
        *,
        as_of: datetime | None = None,
        mail: MailPort | None = None,
        use_default_mail: bool = False,
    ) -> dict[str, Any]:
        effective_mail = (
            mail if mail is not None else (self._default_mail if use_default_mail else None)
        )
        return self._repo.run_retention_sweep(as_of=as_of, mail=effective_mail)
