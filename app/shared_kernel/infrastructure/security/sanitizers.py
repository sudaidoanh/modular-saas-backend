from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from app.shared_kernel.domain.exceptions import ValidationError

_ALLOWED_ABSOLUTE_SCHEMES = frozenset({"http", "https"})
_CSV_DANGEROUS_LEADING = ("=", "+", "-", "@", "\t", "\r")
_CSV_DANGEROUS_AFTER_SPACE = ("=", "+", "-", "@")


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
