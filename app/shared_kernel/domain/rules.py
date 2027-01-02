from __future__ import annotations

import calendar
import html
import json
import math
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.domain.exceptions import ValidationError

REQUEST_ID_HEADER = "X-Request-ID"
SAFE_REQUEST_ID_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
MAX_LOGO_BYTES = 512 * 1024  # 512 KiB

_ALLOWED_ABSOLUTE_SCHEMES = frozenset({"http", "https"})
_CSV_DANGEROUS_LEADING = ("=", "+", "-", "@", "\t", "\r")
_CSV_DANGEROUS_AFTER_SPACE = ("=", "+", "-", "@")
_SVG_FORBIDDEN_SUBSTRINGS = (
    "<script",
    "</script",
    "<foreignobject",
    "<iframe",
    "<embed",
    "<object",
    "<!doctype",
    "<!entity",
    "<animate",
    "<set",
    "<use",
    "javascript:",
    "vbscript:",
    "data:text/html",
    "data:image/svg+xml",
)
_SVG_EVENT_HANDLER_RE = re.compile(r"\bon[a-z]+\s*=", re.IGNORECASE)
_ASCII_CONTROL_OR_SPACE_RE = re.compile(r"[\x00-\x20]+")

SUPPORTED_LOCALES: tuple[str, str] = ("en", "vi")

DEFAULT_FREE_MODULES: frozenset[ModuleKey] = frozenset({ModuleKey.BLOG})
MODULE_DEPENDENCIES: dict[ModuleKey, tuple[ModuleKey, ...]] = {
    ModuleKey.INVENTORY: (ModuleKey.COMMERCE,),
}
DEFAULT_RETENTION_DAYS = 30
RETENTION_WARNING_DAYS = 7


def calculate_discounted_module_price(base_price_cents: int, discount_pct: int) -> int:
    """Apply plan module discount percentage (0..90%) to a module's monthly base price."""
    if isinstance(base_price_cents, bool) or not isinstance(base_price_cents, int):
        raise ValueError("base_price_cents must be an integer >= 0")
    if base_price_cents < 0:
        raise ValueError("base_price_cents must be >= 0")
    if isinstance(discount_pct, bool) or not isinstance(discount_pct, int):
        raise ValueError("discount_pct must be an integer between 0 and 90")
    if discount_pct < 0 or discount_pct > 90:
        raise ValueError("discount_pct must be between 0 and 90")
    return round(base_price_cents * (100 - discount_pct) / 100)


def add_calendar_months(
    dt: datetime,
    months: int = 1,
    anchor_day: int | None = None,
) -> datetime:
    """Add calendar months safely, clamping month-end days (e.g. Jan 31 -> Feb 28/29 -> Mar 31)."""
    month_index = (dt.year * 12 + (dt.month - 1)) + months
    target_year, target_month_zero = divmod(month_index, 12)
    target_month = target_month_zero + 1
    last_day = calendar.monthrange(target_year, target_month)[1]
    desired_day = anchor_day if anchor_day is not None else dt.day
    clamped_day = min(max(1, desired_day), last_day)
    return dt.replace(year=target_year, month=target_month, day=clamped_day)


def days_remaining_until(target: datetime, now: datetime | None = None) -> int:
    """Return whole days remaining until target (ceiling, floored at 0)."""
    ref = now if now is not None else datetime.now(UTC)
    if target.tzinfo is None and ref.tzinfo is not None:
        target = target.replace(tzinfo=UTC)
    elif target.tzinfo is not None and ref.tzinfo is None:
        ref = ref.replace(tzinfo=UTC)
    delta_seconds = (target - ref).total_seconds()
    if delta_seconds <= 0:
        return 0
    return max(0, math.ceil(delta_seconds / 86400))


WORKSPACE_TRANSLATION_FIELDS: frozenset[str] = frozenset(
    {"brand_name", "tagline", "seo_title", "seo_description", "seo_keywords"}
)
PRODUCT_TRANSLATION_FIELDS: frozenset[str] = frozenset(
    {"name", "description", "seo_title", "seo_description"}
)
CATEGORY_TRANSLATION_FIELDS: frozenset[str] = frozenset({"name", "description"})
BLOG_TRANSLATION_FIELDS: frozenset[str] = frozenset(
    {"title", "excerpt", "body", "content_md", "seo_title", "seo_description"}
)
LOOKUP_TRANSLATION_FIELDS: frozenset[str] = frozenset({"subject_name", "summary", "description"})
BRANCH_TRANSLATION_FIELDS: frozenset[str] = frozenset({"name", "description", "address"})


def resolve_locale(lang: str | None, accept_language: str | None = None) -> str:
    """Resolve locale code ('vi' or 'en') from explicit ?lang= or Accept-Language header."""
    if lang is not None and lang.strip():
        return "vi" if lang.strip().lower().startswith("vi") else "en"
    if accept_language is not None and accept_language.strip():
        return "vi" if accept_language.strip().lower().startswith("vi") else "en"
    return "en"


def normalize_translations(
    raw: dict[str, dict[str, Any]] | None,
    allowed_fields: frozenset[str],
) -> dict[str, dict[str, str]]:
    """Keep only supported locale keys ('en', 'vi') and trimmed non-empty allowed string fields."""
    if not raw or not isinstance(raw, dict):
        return {}
    normalized: dict[str, dict[str, str]] = {}
    for locale_key, field_map in raw.items():
        loc = str(locale_key).strip().lower()
        if loc not in SUPPORTED_LOCALES or not isinstance(field_map, dict):
            continue
        cleaned_fields: dict[str, str] = {}
        for field_key, value in field_map.items():
            key = str(field_key).strip()
            if key not in allowed_fields or not isinstance(value, str):
                continue
            trimmed = value.strip()
            if trimmed:
                cleaned_fields[key] = trimmed
        if cleaned_fields:
            normalized[loc] = cleaned_fields
    return normalized


def parse_translations_json(raw: Any) -> dict[str, dict[str, str]]:
    """Safely parse JSONB/JSON string column into a normalized translations mapping."""
    parsed: Any = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
    if not isinstance(parsed, dict):
        return {}
    result: dict[str, dict[str, str]] = {}
    for locale_key, field_map in parsed.items():
        loc = str(locale_key).strip().lower()
        if loc not in SUPPORTED_LOCALES or not isinstance(field_map, dict):
            continue
        entries = {
            str(k): v.strip() for k, v in field_map.items() if isinstance(v, str) and v.strip()
        }
        if entries:
            result[loc] = entries
    return result


def apply_localized_fields(
    record: dict[str, Any],
    lang: str | None,
    fields: tuple[str, ...],
) -> dict[str, Any]:
    """Return a shallow copy overriding requested fields and seo_* from translations[lang]."""
    out = dict(record)
    translations = out.get("translations")
    if not isinstance(translations, dict):
        translations = {}
    out["translations"] = translations

    resolved_lang = resolve_locale(lang)
    loc_map = translations.get(resolved_lang)
    if not isinstance(loc_map, dict):
        return out

    for field in fields:
        val = loc_map.get(field)
        if isinstance(val, str) and val.strip():
            out[field] = val.strip()

    for seo_field in ("seo_title", "seo_description"):
        val = loc_map.get(seo_field)
        if isinstance(val, str) and val.strip():
            out[seo_field] = val.strip()

    return out


def apply_localized_blog_post(post: dict[str, Any], lang: str | None) -> dict[str, Any]:
    """Localize blog post fields, mapping translation key 'body' (or 'content_md') to content_md."""
    out = apply_localized_fields(
        post,
        lang,
        ("title", "excerpt", "content_md", "seo_title", "seo_description"),
    )
    resolved_lang = resolve_locale(lang)
    loc_map = out["translations"].get(resolved_lang)
    if isinstance(loc_map, dict):
        loc_content_md = loc_map.get("content_md")
        loc_body = loc_map.get("body")
        if (
            not (isinstance(loc_content_md, str) and loc_content_md.strip())
            and isinstance(loc_body, str)
            and loc_body.strip()
        ):
            out["content_md"] = loc_body.strip()
    return out


def validate_safe_url(
    value: str | None,
    field_name: str,
    *,
    allow_relative: bool = True,
    allow_anchor: bool = False,
) -> str | None:
    """Validate URLs against XSS/SSRF/scheme-injection attacks (OWASP A03/A10)."""
    if value is None:
        return None

    cleaned = value.strip()
    if not cleaned:
        return None

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValidationError(f"Unsafe URL scheme in {field_name}")

    if cleaned.startswith("#"):
        if allow_anchor:
            return cleaned
        raise ValidationError(f"Unsafe URL scheme in {field_name}")

    if cleaned.startswith("//") or cleaned.startswith("/\\"):
        raise ValidationError(f"Unsafe URL scheme in {field_name}")

    if cleaned.startswith("/"):
        if allow_relative:
            return cleaned
        raise ValidationError(f"Unsafe URL scheme in {field_name}")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme in _ALLOWED_ABSOLUTE_SCHEMES and parsed.netloc:
        return cleaned

    raise ValidationError(f"Unsafe URL scheme in {field_name}")


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize CSV formula injection (OWASP A03) by quoting dangerous leading chars."""
    if value is None:
        return ""

    text_val = str(value)
    if not text_val:
        return ""

    if text_val.startswith(_CSV_DANGEROUS_LEADING):
        return f"'{text_val}"

    stripped_leading = text_val.lstrip()
    if stripped_leading.startswith(_CSV_DANGEROUS_AFTER_SPACE):
        return f"'{text_val}"

    return text_val


def sanitize_log_value(value: Any) -> str:
    """Strip CR, LF, and NUL characters to prevent log-injection / forged entries (OWASP A09)."""
    if value is None:
        return ""
    return str(value).replace("\r", "").replace("\n", "").replace("\x00", "")


def validate_logo_upload(
    raw_bytes: bytes,
    filename: str | None,
    content_type: str | None,
) -> tuple[str, str]:
    """Validate uploaded logo bytes by magic header and sanitize SVG against XSS."""
    _ = filename, content_type
    if not raw_bytes:
        raise ValidationError("Logo file cannot be empty")
    if len(raw_bytes) > MAX_LOGO_BYTES:
        raise ValidationError("Logo file exceeds maximum allowed size of 512 KB")

    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("png", "image/png")
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return ("jpg", "image/jpeg")
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return ("webp", "image/webp")

    try:
        decoded = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        decoded = ""

    if decoded:
        trimmed = decoded.lstrip("\ufeff \t\r\n")
        lowered = trimmed.lower()
        if lowered.startswith("<svg") or (lowered.startswith("<?xml") and "<svg" in lowered):
            unescaped = trimmed
            for _ in range(3):
                nxt = html.unescape(unescaped)
                if nxt == unescaped:
                    break
                unescaped = nxt
            unescaped_lower = unescaped.lower()
            compact_lower = _ASCII_CONTROL_OR_SPACE_RE.sub("", unescaped_lower)
            for candidate in (lowered, unescaped_lower, compact_lower):
                for forbidden in _SVG_FORBIDDEN_SUBSTRINGS:
                    if forbidden in candidate:
                        raise ValidationError(
                            "Unsafe SVG logo rejected: scripts, foreignObject, XXE, and "
                            "active elements or URIs are forbidden"
                        )
            if _SVG_EVENT_HANDLER_RE.search(lowered) or _SVG_EVENT_HANDLER_RE.search(
                unescaped_lower
            ):
                raise ValidationError(
                    "Unsafe SVG logo rejected: inline event handlers are forbidden"
                )
            return ("svg", "image/svg+xml")

    raise ValidationError("Unsupported logo format. Allowed: PNG, JPEG, WEBP, SVG (<= 512 KB)")
