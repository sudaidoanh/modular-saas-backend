from __future__ import annotations

import sys

from app.platform.billing.wiring import build_monthly_close_service


def close_month_for_all_companies(billing_month: str | None = None) -> list[dict[str, object]]:
    """Run on the 1st of every month (Kubernetes CronJob: 0 0 1 * *)."""
    return build_monthly_close_service().close_month_for_all_companies(billing_month)


run_monthly_commission_close = close_month_for_all_companies


def main() -> None:
    """Kubernetes monthly 1% commission close CronJob entrypoint."""
    target = sys.argv[1] if len(sys.argv) > 1 else None
    results = close_month_for_all_companies(target)
    print(f"[monthly-billing] Issued/updated {len(results)} monthly 1% commission invoices.")


if __name__ == "__main__":
    main()
