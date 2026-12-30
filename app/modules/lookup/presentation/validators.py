from __future__ import annotations

from typing import Any

from app.shared_kernel.domain.exceptions import ValidationError


def validate_lookup_update_payload(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("category") is not None:
        clean_cat = str(data["category"]).strip()
        if len(clean_cat) < 2 or len(clean_cat) > 64:
            raise ValidationError("Lookup category must be between 2 and 64 characters")

    if data.get("subject_name") is not None:
        clean_subj = str(data["subject_name"]).strip()
        if len(clean_subj) < 2 or len(clean_subj) > 160:
            raise ValidationError("Lookup subject_name must be between 2 and 160 characters")

    if data.get("status_badge") is not None:
        clean_badge = str(data["status_badge"]).strip()
        if not clean_badge or len(clean_badge) > 40:
            raise ValidationError("Lookup status_badge must be between 1 and 40 characters")

    if data.get("query_fee_cents") is not None and int(data["query_fee_cents"]) < 0:
        raise ValidationError("query_fee_cents must be >= 0")

    return data
