from __future__ import annotations

from typing import Any

from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url


def validate_workspace_layout_payload(payload: dict[str, Any]) -> dict[str, Any]:
    raw_menu = payload.get("header_menu")
    if isinstance(raw_menu, list):
        sanitized_menu: list[dict[str, Any]] = []
        for item in raw_menu:
            if isinstance(item, dict):
                copied = dict(item)
                if "href" in copied:
                    safe_href = validate_safe_url(
                        str(copied["href"]) if copied["href"] is not None else None,
                        "header_menu.href",
                        allow_relative=True,
                        allow_anchor=True,
                    )
                    copied["href"] = safe_href or "#"
                sanitized_menu.append(copied)
            else:
                sanitized_menu.append(item)
        payload = {**payload, "header_menu": sanitized_menu}
    return payload
