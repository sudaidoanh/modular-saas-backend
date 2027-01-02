from __future__ import annotations

from typing import Any

from app.shared_kernel.domain.exceptions import ValidationError


def validate_lookup_price_cents(price_cents: int) -> int:
    if isinstance(price_cents, bool) or not isinstance(price_cents, int) or price_cents < 0:
        raise ValidationError("query_fee_cents must be >= 0")
    return price_cents


def validate_lookup_record_payload(
    data: dict[str, Any],
    *,
    partial: bool = False,
) -> dict[str, Any]:
    if not partial:
        raw_code = data.get("record_code")
        if raw_code is None or not str(raw_code).strip():
            raise ValidationError("Lookup record_code is required")

    if data.get("category") is not None:
        clean_cat = str(data["category"]).strip()
        if len(clean_cat) < 2 or len(clean_cat) > 64:
            raise ValidationError("Lookup category must be between 2 and 64 characters")
    elif not partial:
        raise ValidationError("Lookup category must be between 2 and 64 characters")

    if data.get("subject_name") is not None:
        clean_subj = str(data["subject_name"]).strip()
        if len(clean_subj) < 2 or len(clean_subj) > 160:
            raise ValidationError("Lookup subject_name must be between 2 and 160 characters")
    elif not partial:
        raise ValidationError("Lookup subject_name must be between 2 and 160 characters")

    if data.get("status_badge") is not None:
        clean_badge = str(data["status_badge"]).strip()
        if not clean_badge or len(clean_badge) > 40:
            raise ValidationError("Lookup status_badge must be between 1 and 40 characters")

    if data.get("query_fee_cents") is not None:
        validate_lookup_price_cents(data["query_fee_cents"])

    return data
