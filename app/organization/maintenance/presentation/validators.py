from __future__ import annotations

from app.shared_kernel.domain.constants import MAX_TECH_TTL_DAYS, TRACEABLE_MODULES
from app.shared_kernel.domain.exceptions import ValidationError


def validate_technician_email_and_ttl(email: str, full_name: str, ttl_days: int) -> None:
    if "@" not in email.strip().lower():
        raise ValidationError("A valid email address is required")
    if not full_name.strip():
        raise ValidationError("Full name is required")
    if ttl_days < 1 or ttl_days > MAX_TECH_TTL_DAYS:
        raise ValidationError(f"ttl_days must be between 1 and {MAX_TECH_TTL_DAYS}")


def validate_traceable_module_code(module_code: str) -> str:
    norm = module_code.strip().lower()
    if norm not in TRACEABLE_MODULES:
        raise ValidationError(
            f"Unsupported traceable module '{module_code}'. "
            f"Allowed modules: {', '.join(TRACEABLE_MODULES)}"
        )
    return norm
