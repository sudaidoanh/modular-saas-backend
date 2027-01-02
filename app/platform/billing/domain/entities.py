from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class BillingCycleWindow:
    period_start: datetime
    period_end: datetime
    next_billing_at: datetime
    billing_month: str
    due_date: date


@dataclass(frozen=True)
class InvoiceTotals:
    plan_fee_cents: int
    modules_fee_cents: int
    gross_sales_cents: int
    refunds_cents: int
    net_sales_cents: int
    commission_rate_bps: int
    commission_due_cents: int
    total_due_cents: int


@dataclass(frozen=True)
class RetentionWarningDecision:
    days_remaining: int
    in_warning_window: bool
    is_expired: bool
