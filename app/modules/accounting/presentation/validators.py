from __future__ import annotations

import re
from datetime import date
from uuid import UUID

from app.shared_kernel.domain.exceptions import ValidationError

PERIOD_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def validate_date_range(date_from: date | None, date_to: date | None) -> None:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError(
            f"Invalid date range: date_from ({date_from.isoformat()}) "
            f"is after date_to ({date_to.isoformat()})"
        )


def validate_period_month(period_month: str) -> str:
    if not PERIOD_MONTH_RE.match(period_month):
        raise ValidationError(f"Invalid period_month '{period_month}': expected YYYY-MM")
    return period_month


def validate_journal_lines_balanced(lines: list[tuple[str, int, int, str]]) -> None:
    total_debit = sum(dr for _, dr, _, _ in lines)
    total_credit = sum(cr for _, _, cr, _ in lines)
    if total_debit <= 0 or total_debit != total_credit:
        raise ValidationError(
            f"Unbalanced journal entry: debit={total_debit} != credit={total_credit}"
        )
