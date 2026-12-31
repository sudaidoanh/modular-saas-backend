from __future__ import annotations

import sys
from uuid import UUID

from app.platform.billing.infrastructure.repository import (
    SqlAlchemyBillingRepository,
    current_billing_month,
)
from app.platform.companies.public import list_companies_with_subscriptions


def close_month_for_all_companies(billing_month: str | None = None) -> list[dict[str, object]]:
    """Run on the 1st of every month (Kubernetes CronJob: 0 0 1 * *)."""
    month = billing_month or current_billing_month()
    billing_repo = SqlAlchemyBillingRepository()
    companies = list_companies_with_subscriptions()
    issued: list[dict[str, object]] = []
    for c in companies:
        try:
            raw_id = c["id"]
            cid = raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
            inv = billing_repo.generate_monthly_invoice(
                company_id=cid,
                company_slug=str(c["slug"]),
                billing_month=month,
            )
            issued.append(inv)
        except Exception as exc:
            print(f"[monthly-billing] skipped {c['slug']}: {exc}", flush=True)
    return issued


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else None
    results = close_month_for_all_companies(target)
    print(f"[monthly-billing] Issued/updated {len(results)} monthly 1% commission invoices.")
