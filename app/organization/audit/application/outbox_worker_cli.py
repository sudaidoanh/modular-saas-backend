from __future__ import annotations

import json
from typing import Any

from app.organization.audit.infrastructure.repository import SqlAlchemyOutboxRepository
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter


def run_outbox_relay_cycle(
    mail: MailPort | None = None,
    max_batch: int = 50,
    retry_backoff_seconds: int = 30,
) -> dict[str, Any]:
    """Relay pending outbox events across all active company schemas."""
    company_repo = SqlAlchemyCompanyRepository()
    outbox_repo = SqlAlchemyOutboxRepository()
    adapter: MailPort = mail or SmtpMailAdapter()

    companies_summary: dict[str, dict[str, Any]] = {}
    totals = {"relayed_count": 0, "failed_count": 0, "dead_lettered_count": 0}
    errors: dict[str, str] = {}

    for company in company_repo.list_companies():
        if str(company.get("status", "")) != "active":
            continue
        slug = str(company["slug"])
        try:
            ctx = company_repo.get_active_company_by_slug(slug)
            res = outbox_repo.relay_pending_events(
                ctx,
                adapter,
                max_batch=max_batch,
                retry_backoff_seconds=retry_backoff_seconds,
            )
            companies_summary[slug] = res
            totals["relayed_count"] += res["relayed_count"]
            totals["failed_count"] += res["failed_count"]
            totals["dead_lettered_count"] += res["dead_lettered_count"]
        except Exception as exc:
            err_msg = str(exc)[:400]
            companies_summary[slug] = {"error": err_msg}
            errors[slug] = err_msg

    return {
        "companies_processed": len(companies_summary),
        "totals": totals,
        "companies": companies_summary,
        "errors": errors,
    }


def main() -> None:
    """Kubernetes transactional outbox relay worker entrypoint."""
    result = run_outbox_relay_cycle()
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
