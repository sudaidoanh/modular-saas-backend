from __future__ import annotations

from app.organization.maintenance.domain.rules import (
    validate_maintenance_ttl_days,
    validate_readonly_module_scope,
)
from app.shared_kernel.domain.exceptions import ValidationError


def validate_technician_email_and_ttl(email: str, full_name: str, ttl_days: int) -> None:
    if "@" not in email.strip().lower():
        raise ValidationError("A valid email address is required")
    if not full_name.strip():
        raise ValidationError("Full name is required")
    validate_maintenance_ttl_days(ttl_days)


def validate_traceable_module_code(module_code: str) -> str:
    return validate_readonly_module_scope(module_code)
