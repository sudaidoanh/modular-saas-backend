from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url

_CUSTOM_PAGE_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_ALLOWED_SECTION_TYPES: frozenset[str] = frozenset(
    {"hero", "rich_text", "cards", "cta_banner", "branches", "products"}
)
_PAGE_TEXT_LIMITS: tuple[tuple[str, int], ...] = (
    ("title_vi", 160),
    ("subtitle", 300),
    ("subtitle_vi", 300),
    ("seo_title", 160),
    ("seo_title_vi", 160),
    ("seo_description", 300),
    ("seo_description_vi", 300),
)
_SECTION_TEXT_LIMITS: tuple[tuple[str, int], ...] = (
    ("heading", 180),
    ("heading_vi", 180),
    ("body", 4000),
    ("body_vi", 4000),
    ("cta_label", 80),
    ("cta_label_vi", 80),
    ("category_slug", 80),
)
_ITEM_TEXT_LIMITS: tuple[tuple[str, int], ...] = (
    ("title", 160),
    ("title_vi", 160),
    ("description", 600),
    ("description_vi", 600),
)


def _clean_text(value: Any, field: str, max_len: int, *, required: bool = False) -> str:
    if value is None:
        cleaned = ""
    elif isinstance(value, str):
        cleaned = value.strip()
    else:
        raise ValidationError(f"{field} must be a string")
    if required and not cleaned:
        raise ValidationError(f"{field} is required")
    if len(cleaned) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters")
    return cleaned


def _require_dict_list(
    raw: Any, field: str, max_len: int, *, allow_none: bool = True
) -> list[dict[str, Any]]:
    if raw is None and allow_none:
        return []
    if not isinstance(raw, list):
        raise ValidationError(f"{field} must be a list")
    if len(raw) > max_len:
        raise ValidationError(f"{field} exceeds maximum of {max_len}")
    out: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValidationError(f"{field}[{idx}] must be an object")
        out.append(entry)
    return out


def _sanitize_page_sections(raw_sections: Any, prefix: str) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    for idx, sec in enumerate(_require_dict_list(raw_sections, f"{prefix}.sections", 20)):
        sp = f"{prefix}.sections[{idx}]"
        sec_type = _clean_text(sec.get("type"), f"{sp}.type", 32, required=True).lower()
        if sec_type not in _ALLOWED_SECTION_TYPES:
            raise ValidationError(f"{sp}.type '{sec_type}' is not supported")
        raw_href = sec.get("cta_href")
        if raw_href is not None and not isinstance(raw_href, str):
            raise ValidationError(f"{sp}.cta_href must be a string")
        safe_href = validate_safe_url(
            raw_href, f"{sp}.cta_href", allow_relative=True, allow_anchor=True
        )
        items = [
            {k: _clean_text(it.get(k), f"{sp}.items[{i}].{k}", lim) for k, lim in _ITEM_TEXT_LIMITS}
            for i, it in enumerate(_require_dict_list(sec.get("items"), f"{sp}.items", 12))
        ]
        cleaned: dict[str, Any] = {
            "id": _clean_text(sec.get("id"), f"{sp}.id", 80) or f"sec-{uuid4().hex[:8]}",
            "type": sec_type,
            "cta_href": safe_href or "",
            "items": items,
        }
        for key, max_len in _SECTION_TEXT_LIMITS:
            cleaned[key] = _clean_text(sec.get(key), f"{sp}.{key}", max_len)
        sections.append(cleaned)
    return sections


def _sanitize_custom_pages(raw_pages: Any) -> list[dict[str, Any]]:
    seen_slugs: set[str] = set()
    pages: list[dict[str, Any]] = []
    for idx, page in enumerate(_require_dict_list(raw_pages, "custom_pages", 50, allow_none=False)):
        pp = f"custom_pages[{idx}]"
        slug = str(page.get("slug", "")).strip().lower()
        if not slug or len(slug) > 64 or not _CUSTOM_PAGE_SLUG_RE.fullmatch(slug):
            raise ValidationError(f"{pp}.slug must be 1-64 lowercase alphanumeric/hyphen chars")
        if slug in seen_slugs:
            raise ValidationError(f"Duplicate custom page slug '{slug}'")
        seen_slugs.add(slug)
        raw_pub = page.get("published", True)
        if raw_pub is not None and not isinstance(raw_pub, bool):
            raise ValidationError(f"{pp}.published must be a boolean")
        cleaned: dict[str, Any] = {
            "id": _clean_text(page.get("id"), f"{pp}.id", 80) or f"page-{uuid4().hex[:8]}",
            "slug": slug,
            "title": _clean_text(page.get("title"), f"{pp}.title", 160, required=True),
            "published": True if raw_pub is None else raw_pub,
            "sections": _sanitize_page_sections(page.get("sections"), pp),
        }
        for key, max_len in _PAGE_TEXT_LIMITS:
            cleaned[key] = _clean_text(page.get(key), f"{pp}.{key}", max_len)
        pages.append(cleaned)
    return pages


def _sanitize_nav_items(items: Any, field_prefix: str) -> Any:
    if not isinstance(items, list):
        return items
    sanitized: list[Any] = []
    for item in items:
        if isinstance(item, dict):
            copied = dict(item)
            if isinstance(copied.get("label_vi"), str):
                copied["label_vi"] = copied["label_vi"].strip()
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
    if "custom_pages" in out:
        out["custom_pages"] = _sanitize_custom_pages(out["custom_pages"])
    if "logo_url" in out:
        out["logo_url"] = validate_safe_url(out["logo_url"], "logo_url", allow_relative=True)
    for limit_key in ("home_featured_limit", "home_blog_limit", "home_lookup_limit"):
        if limit_key in out and out[limit_key] is not None:
            val = int(out[limit_key])
            if val < 1 or val > 24:
                raise ValidationError(f"{limit_key} must be between 1 and 24")
            out[limit_key] = val
    return out
