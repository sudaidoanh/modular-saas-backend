from __future__ import annotations

from app.shared_kernel.domain.constants import MAX_TECH_TTL_DAYS, TRACEABLE_MODULES
from app.shared_kernel.domain.exceptions import ValidationError

MAX_MAINTENANCE_TTL_HOURS = MAX_TECH_TTL_DAYS * 24


def validate_maintenance_ttl_days(ttl_days: int) -> int:
    """Validate temporary maintenance technician TTL in days (strict int, 1..MAX_TECH_TTL_DAYS)."""
    if isinstance(ttl_days, bool) or not isinstance(ttl_days, int):
        raise ValidationError(f"ttl_days must be an integer between 1 and {MAX_TECH_TTL_DAYS}")
    if ttl_days < 1 or ttl_days > MAX_TECH_TTL_DAYS:
        raise ValidationError(f"ttl_days must be between 1 and {MAX_TECH_TTL_DAYS}")
    return ttl_days


def validate_maintenance_ttl_hours(
    duration_hours: int,
    *,
    field_name: str = "requested_duration_hours",
) -> int:
    """Validate read-only trace grant duration in hours (strict int, 1..720)."""
    if isinstance(duration_hours, bool) or not isinstance(duration_hours, int):
        raise ValidationError(
            f"{field_name} must be an integer between 1 and {MAX_MAINTENANCE_TTL_HOURS}"
        )
    if duration_hours < 1 or duration_hours > MAX_MAINTENANCE_TTL_HOURS:
        raise ValidationError(f"{field_name} must be between 1 and {MAX_MAINTENANCE_TTL_HOURS}")
    return duration_hours


def validate_readonly_module_scope(module_code: str) -> str:
    """Validate and normalize a read-only traceable module scope identifier."""
    if not isinstance(module_code, str):
        raise ValidationError("module_code must be a string")
    norm = module_code.strip().lower()
    if norm not in TRACEABLE_MODULES:
        raise ValidationError(
            f"Unsupported traceable module '{module_code}'. "
            f"Must be one of: {', '.join(TRACEABLE_MODULES)}"
        )
    return norm
