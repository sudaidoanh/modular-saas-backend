from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urlsplit

from app.shared_kernel.domain.exceptions import ValidationError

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
