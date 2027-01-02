from __future__ import annotations

import hashlib
from uuid import UUID

from app.shared_kernel.domain.exceptions import ValidationError


def normalize_customer_portal_email(email: str) -> str:
    """Normalize and validate a customer portal email address."""
    if not isinstance(email, str):
        raise ValidationError("A valid email address is required")
    norm = email.strip().lower()
    if "@" not in norm or len(norm) < 4:
        raise ValidationError("A valid email address is required")
    return norm


def validate_otp_max_failed_attempts(max_failed_attempts: int) -> int:
    """Validate max failed OTP attempts threshold (strict positive integer)."""
    if (
        isinstance(max_failed_attempts, bool)
        or not isinstance(max_failed_attempts, int)
        or max_failed_attempts < 1
    ):
        raise ValidationError("max_failed_attempts must be a positive integer")
    return max_failed_attempts


def hash_customer_otp(company_id: UUID, norm_email: str, code: str) -> str:
    """Derive a deterministic SHA-256 OTP hash scoped to company + normalized email."""
    return hashlib.sha256(f"{company_id}:{norm_email}:{code}".encode()).hexdigest()
