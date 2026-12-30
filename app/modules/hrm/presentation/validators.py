from __future__ import annotations

import re
from uuid import UUID

from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal
from app.shared_kernel.presentation.dependencies import enforce_branch_scope

PAY_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def validate_pay_month(pay_month: str) -> str:
    if not PAY_MONTH_RE.match(pay_month):
        raise ValidationError(f"Invalid pay_month '{pay_month}': expected YYYY-MM")
    return pay_month


def resolve_hrm_branch_scope(
    principal: AuthPrincipal,
    company_slug: str,
    requested_branch_id: str | None,
) -> str | None:
    effective_branch = enforce_branch_scope(principal, company_slug, requested_branch_id)
    if effective_branch is not None:
        parse_uuid(effective_branch, "branch_id")
    return effective_branch
