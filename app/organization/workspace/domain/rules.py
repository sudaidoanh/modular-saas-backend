from __future__ import annotations

import re
from typing import Any, Protocol
from uuid import uuid4

from app.shared_kernel.domain.exceptions import ValidationError


class UrlValidator(Protocol):
    def __call__(
        self,
        value: str | None,
        field_name: str,
        *,
        allow_relative: bool = True,
        allow_anchor: bool = False,
    ) -> str | None: ...


_CUSTOM_PAGE_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
RESERVED_PAGE_SLUGS: frozenset[str] = frozenset(
    {
        "admin",
        "api",
        "platform",
        "www",
        "catalog",
        "blog",
        "lookup",
        "login",
        "logout",
        "my-portal",
        "cart",
        "checkout",
        "pages",
        "products",
        "sitemap",
        "robots",
    }
)
ALLOWED_SECTION_TYPES: frozenset[str] = frozenset(
    {"hero", "rich_text", "cards", "cta_banner", "branches", "products"}
)
_MAX_CTA_HREF_LEN = 500
_MAX_NAV_LABEL_VI_LEN = 120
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


def _sanitize_page_sections(
    raw_sections: Any, prefix: str, *, url_validator: UrlValidator
) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    for idx, sec in enumerate(_require_dict_list(raw_sections, f"{prefix}.sections", 20)):
        sp = f"{prefix}.sections[{idx}]"
        sec_type = _clean_text(sec.get("type"), f"{sp}.type", 32, required=True).lower()
        if sec_type not in ALLOWED_SECTION_TYPES:
            raise ValidationError(f"{sp}.type '{sec_type}' is not supported")
        raw_href = sec.get("cta_href")
        if raw_href is not None and not isinstance(raw_href, str):
            raise ValidationError(f"{sp}.cta_href must be a string")
        if isinstance(raw_href, str) and len(raw_href.strip()) > _MAX_CTA_HREF_LEN:
            raise ValidationError(f"{sp}.cta_href must be at most {_MAX_CTA_HREF_LEN} characters")
        safe_href = url_validator(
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


def sanitize_custom_pages(raw_pages: Any, *, url_validator: UrlValidator) -> list[dict[str, Any]]:
    seen_slugs: set[str] = set()
    pages: list[dict[str, Any]] = []
    for idx, page in enumerate(_require_dict_list(raw_pages, "custom_pages", 50, allow_none=False)):
        pp = f"custom_pages[{idx}]"
        slug = _clean_text(page.get("slug"), f"{pp}.slug", 64, required=True).lower()
        if not _CUSTOM_PAGE_SLUG_RE.fullmatch(slug):
            raise ValidationError(f"{pp}.slug must be 1-64 lowercase alphanumeric/hyphen chars")
        if slug in RESERVED_PAGE_SLUGS:
            raise ValidationError(f"{pp}.slug '{slug}' is reserved")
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
            "sections": _sanitize_page_sections(
                page.get("sections"), pp, url_validator=url_validator
            ),
        }
        for key, max_len in _PAGE_TEXT_LIMITS:
            cleaned[key] = _clean_text(page.get(key), f"{pp}.{key}", max_len)
        pages.append(cleaned)
    return pages


def sanitize_nav_items(items: Any, field_prefix: str, *, url_validator: UrlValidator) -> Any:
    if not isinstance(items, list):
        return items
    sanitized: list[Any] = []
    for idx, item in enumerate(items):
        if isinstance(item, dict):
            copied = dict(item)
            if "label_vi" in copied and copied["label_vi"] is not None:
                copied["label_vi"] = _clean_text(
                    copied["label_vi"], f"{field_prefix}[{idx}].label_vi", _MAX_NAV_LABEL_VI_LEN
                )
            for link_key in ("href", "path"):
                if link_key in copied and copied[link_key] is not None:
                    safe_link = url_validator(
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


def sanitize_workspace_layout_payload(
    payload: dict[str, Any], *, url_validator: UrlValidator
) -> dict[str, Any]:
    out = dict(payload)
    if "header_menu" in out:
        out["header_menu"] = sanitize_nav_items(
            out["header_menu"], "header_menu", url_validator=url_validator
        )
    if "storefront_sidebar" in out:
        out["storefront_sidebar"] = sanitize_nav_items(
            out["storefront_sidebar"], "storefront_sidebar", url_validator=url_validator
        )
    if "custom_pages" in out:
        out["custom_pages"] = sanitize_custom_pages(
            out["custom_pages"], url_validator=url_validator
        )
    if "logo_url" in out:
        out["logo_url"] = url_validator(out["logo_url"], "logo_url", allow_relative=True)
    for limit_key in ("home_featured_limit", "home_blog_limit", "home_lookup_limit"):
        if limit_key in out and out[limit_key] is not None:
            val = int(out[limit_key])
            if val < 1 or val > 24:
                raise ValidationError(f"{limit_key} must be between 1 and 24")
            out[limit_key] = val
    return out


def filter_published_custom_pages(pages: Any) -> list[dict[str, Any]]:
    if not isinstance(pages, list):
        return []
    return [p for p in pages if isinstance(p, dict) and p.get("published", True) is True]


def _pick_localized_str(data: dict[str, Any], field: str, resolved_lang: str) -> str:
    if resolved_lang == "vi":
        vi_val = data.get(f"{field}_vi")
        if isinstance(vi_val, str) and vi_val.strip():
            return vi_val.strip()
    base = data.get(field)
    return base.strip() if isinstance(base, str) else ""


def localize_custom_page(page: dict[str, Any], resolved_lang: str) -> dict[str, Any]:
    localized = dict(page)
    for key in ("title", "subtitle", "seo_title", "seo_description"):
        localized[key] = _pick_localized_str(page, key, resolved_lang)
    sections: list[dict[str, Any]] = []
    for sec in page.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        sec_copy = dict(sec)
        for key in ("heading", "body", "cta_label"):
            sec_copy[key] = _pick_localized_str(sec, key, resolved_lang)
        items: list[dict[str, Any]] = []
        for item in sec.get("items") or []:
            if not isinstance(item, dict):
                continue
            item_copy = dict(item)
            for key in ("title", "description"):
                item_copy[key] = _pick_localized_str(item, key, resolved_lang)
            items.append(item_copy)
        sec_copy["items"] = items
        sections.append(sec_copy)
    localized["sections"] = sections
    return localized
