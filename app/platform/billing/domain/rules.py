from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.platform.billing.domain.entities import (
    BillingCycleWindow,
    InvoiceTotals,
    RetentionWarningDecision,
)
from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.rules import (
    RETENTION_WARNING_DAYS,
    add_calendar_months,
    days_remaining_until,
)

MAX_COMMISSION_RATE_BPS = 10_000
VALID_ACCRUAL_ENTRY_TYPES: frozenset[str] = frozenset({"sale", "refund_reversal"})


def _require_int(
    value: Any,
    field_name: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field_name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field_name} must be <= {maximum}")
    return value


def ensure_utc_datetime(dt: datetime) -> datetime:
    """Normalize a naive datetime to UTC; preserve timezone-aware datetimes."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def current_billing_month(now: datetime | None = None) -> str:
    ref = ensure_utc_datetime(now) if now is not None else datetime.now(UTC)
    return ref.strftime("%Y-%m")


def first_day_of_next_month(billing_month: str) -> date:
    """Due date for monthly 1% GMV commission is always the 1st of the following month."""
    if not isinstance(billing_month, str):
        raise ValidationError("billing_month must be formatted as YYYY-MM")
    parts = billing_month.strip().split("-")
    if len(parts) != 2 or len(parts[0]) != 4 or len(parts[1]) != 2:
        raise ValidationError(f"Invalid billing_month '{billing_month}': expected YYYY-MM")
    try:
        year, month = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValidationError(f"Invalid billing_month '{billing_month}': expected YYYY-MM") from exc
    if year < 1970 or month < 1 or month > 12:
        raise ValidationError(f"Invalid billing_month '{billing_month}': month out of range")
    if month == 12:
        return date(year + 1, 1, 1)
    return date(year, month + 1, 1)


def calculate_commission_cents(
    amount_cents: int,
    rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
) -> int:
    """Calculate exact platform commission fee (default 1% / 100 bps) with integer validation."""
    amount = _require_int(amount_cents, "amount_cents", minimum=0)
    bps = _require_int(rate_bps, "rate_bps", minimum=0, maximum=MAX_COMMISSION_RATE_BPS)
    return round(amount * bps / 10_000)


def calculate_signed_accrual(
    entry_type: str,
    gross_amount_cents: int,
    rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
) -> tuple[int, int]:
    """Compute signed (gross_amount_cents, commission_cents) for sale or refund_reversal."""
    if entry_type not in VALID_ACCRUAL_ENTRY_TYPES:
        raise ValidationError(
            f"Invalid accrual entry_type '{entry_type}': expected 'sale' or 'refund_reversal'"
        )
    gross_raw = _require_int(gross_amount_cents, "gross_amount_cents")
    abs_gross = abs(gross_raw)
    sign = -1 if entry_type == "refund_reversal" else 1
    commission = calculate_commission_cents(abs_gross, rate_bps)
    return sign * abs_gross, sign * commission


def compute_invoice_totals(
    *,
    plan_fee_cents: int,
    modules_fee_cents: int,
    gross_sales_cents: int,
    refunds_cents: int,
    commission_rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
    commission_due_override_cents: int | None = None,
) -> InvoiceTotals:
    """Compute net sales, 1% commission due, and total statement due in integer cents."""
    plan_fee = _require_int(plan_fee_cents, "plan_fee_cents", minimum=0)
    modules_fee = _require_int(modules_fee_cents, "modules_fee_cents", minimum=0)
    gross_sales = _require_int(gross_sales_cents, "gross_sales_cents", minimum=0)
    refunds = _require_int(refunds_cents, "refunds_cents", minimum=0)
    rate_bps = _require_int(
        commission_rate_bps,
        "commission_rate_bps",
        minimum=0,
        maximum=MAX_COMMISSION_RATE_BPS,
    )
    net_sales = max(gross_sales - refunds, 0)
    if commission_due_override_cents is not None:
        commission_due = _require_int(
            commission_due_override_cents, "commission_due_override_cents", minimum=0
        )
    else:
        commission_due = calculate_commission_cents(net_sales, rate_bps)
    total_due = plan_fee + modules_fee + commission_due
    return InvoiceTotals(
        plan_fee_cents=plan_fee,
        modules_fee_cents=modules_fee,
        gross_sales_cents=gross_sales,
        refunds_cents=refunds,
        net_sales_cents=net_sales,
        commission_rate_bps=rate_bps,
        commission_due_cents=commission_due,
        total_due_cents=total_due,
    )


def resolve_invoice_total_due_cents(
    *,
    plan_fee_cents: int,
    modules_fee_cents: int,
    commission_due_cents: int,
    stored_total_due_cents: int = 0,
) -> int:
    """Return persisted total_due_cents when positive, else sum of plan + modules + commission."""
    plan_fee = _require_int(plan_fee_cents, "plan_fee_cents", minimum=0)
    modules_fee = _require_int(modules_fee_cents, "modules_fee_cents", minimum=0)
    commission_due = _require_int(commission_due_cents, "commission_due_cents", minimum=0)
    stored = _require_int(stored_total_due_cents, "stored_total_due_cents", minimum=0)
    return stored if stored > 0 else (plan_fee + modules_fee + commission_due)


def compute_anniversary_cycle_window(
    next_billing_at: datetime,
    billing_anchor_day: int | None = None,
) -> BillingCycleWindow:
    """Compute the [period_start, period_end) window and next anniversary billing timestamp."""
    period_end = ensure_utc_datetime(next_billing_at)
    if billing_anchor_day is None:
        anchor = period_end.day
    else:
        anchor = _require_int(billing_anchor_day, "billing_anchor_day", minimum=1, maximum=31)
    period_start = add_calendar_months(period_end, -1, anchor_day=anchor)
    next_billing_after = add_calendar_months(period_end, 1, anchor_day=anchor)
    return BillingCycleWindow(
        period_start=period_start,
        period_end=period_end,
        next_billing_at=next_billing_after,
        billing_month=period_end.strftime("%Y-%m"),
        due_date=period_end.date(),
    )


def evaluate_retention_countdown(
    purge_after: datetime,
    now: datetime | None = None,
    warning_days: int = RETENTION_WARNING_DAYS,
) -> RetentionWarningDecision:
    """Evaluate non-negative retention countdown days and 7-day pre-purge warning eligibility."""
    window_days = _require_int(warning_days, "warning_days", minimum=1)
    ref = ensure_utc_datetime(now) if now is not None else datetime.now(UTC)
    target = ensure_utc_datetime(purge_after)
    days_left = max(0, days_remaining_until(target, ref))
    is_expired = target <= ref
    in_warning = (not is_expired) and (target <= ref + timedelta(days=window_days))
    return RetentionWarningDecision(
        days_remaining=days_left,
        in_warning_window=in_warning,
        is_expired=is_expired,
    )
