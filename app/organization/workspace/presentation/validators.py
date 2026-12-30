from __future__ import annotations

from typing import Any

from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url


def _sanitize_nav_items(items: Any, field_prefix: str) -> Any:
    if not isinstance(items, list):
        return items
    sanitized: list[Any] = []
    for item in items:
        if isinstance(item, dict):
            copied = dict(item)
            for link_key in ("href", "path"):
                if link_key in copied and copied[link_key] is not None:
                    safe_link = validate_safe_url(
                        str(copied[link_key]),
                        f"{field_prefix}.{link_key}",
                        allow_relative=True,
                        allow_anchor=True,
                    )
                    copied[link_key] = safe_link or "#"
            sanitized.append(copied)
        else:
            sanitized.append(item)
    return sanitized


def validate_workspace_layout_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    if "header_menu" in out:
        out["header_menu"] = _sanitize_nav_items(out["header_menu"], "header_menu")
    if "storefront_sidebar" in out:
        out["storefront_sidebar"] = _sanitize_nav_items(
            out["storefront_sidebar"], "storefront_sidebar"
        )
    if "logo_url" in out:
        out["logo_url"] = validate_safe_url(out["logo_url"], "logo_url", allow_relative=True)
    for limit_key in ("home_featured_limit", "home_blog_limit", "home_lookup_limit"):
        if limit_key in out and out[limit_key] is not None:
            val = int(out[limit_key])
            if val < 1 or val > 24:
                raise ValidationError(f"{limit_key} must be between 1 and 24")
            out[limit_key] = val
    return out
