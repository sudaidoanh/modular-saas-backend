from __future__ import annotations

from typing import Any

from app.shared_kernel.domain.exceptions import ValidationError


def validate_blog_update_payload(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("title") is not None:
        clean_title = str(data["title"]).strip()
        if len(clean_title) < 3 or len(clean_title) > 180:
            raise ValidationError("Blog title must be between 3 and 180 characters")

    if data.get("seo_title") is not None:
        clean_seo_title = str(data["seo_title"]).strip()
        if len(clean_seo_title) > 160:
            raise ValidationError("seo_title must be at most 160 characters")

    if data.get("seo_description") is not None:
        clean_seo_desc = str(data["seo_description"]).strip()
        if len(clean_seo_desc) > 300:
            raise ValidationError("seo_description must be at most 300 characters")

    return data
