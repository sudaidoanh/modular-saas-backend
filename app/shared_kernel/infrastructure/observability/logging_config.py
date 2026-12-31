from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.shared_kernel.infrastructure.observability.request_context import (
    get_actor_email,
    get_company_slug,
    get_request_id,
)

_STRUCTURED_HANDLER_ATTR = "_modular_saas_structured_handler"
_OPTIONAL_HTTP_FIELDS = ("request_id_source", "method", "path", "status_code", "duration_ms")


def _resolve_level(level: str) -> int:
    clean = level.strip().upper() if level else "INFO"
    resolved = getattr(logging, clean, None)
    return int(resolved) if isinstance(resolved, int) else logging.INFO


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as compact single-line JSON with active trace context."""

    def format(self, record: logging.LogRecord) -> str:
        req_id = getattr(record, "request_id", None) or get_request_id()
        company_slug = getattr(record, "company_slug", None) or get_company_slug()
        actor_email = getattr(record, "actor_email", None) or get_actor_email()

        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": req_id,
            "company_slug": company_slug,
        }
        if actor_email is not None:
            payload["actor_email"] = actor_email

        for field_name in _OPTIONAL_HTTP_FIELDS:
            val = getattr(record, field_name, None)
            if val is not None:
                payload[field_name] = val

        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)

        return json.dumps(payload, separators=(",", ":"), default=str)


def _sanitize_text_field(value: Any) -> str:
    raw = str(value).replace("\r", "\\r").replace("\n", "\\n")
    return "".join(ch if ord(ch) >= 0x20 and ord(ch) != 0x7F else f"\\x{ord(ch):02x}" for ch in raw)


class StructuredTextFormatter(logging.Formatter):
    """Human-readable single-line structured log formatter including request_id and tenant."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).isoformat()
        req_id = _sanitize_text_field(
            getattr(record, "request_id", None) or get_request_id() or "-"
        )
        raw_slug = getattr(record, "company_slug", None) or get_company_slug()
        tenant_part = f" [tenant={_sanitize_text_field(raw_slug)}]" if raw_slug else ""

        extras: list[str] = []
        for field_name in _OPTIONAL_HTTP_FIELDS:
            val = getattr(record, field_name, None)
            if val is not None:
                extras.append(f"{field_name}={_sanitize_text_field(val)}")
        extra_suffix = f" ({' '.join(extras)})" if extras else ""

        safe_msg = _sanitize_text_field(record.getMessage())
        line = (
            f"{ts} {record.levelname} {record.name} "
            f"[req={req_id}]{tenant_part} {safe_msg}{extra_suffix}"
        )
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


def configure_logging(level: str = "INFO", log_format: str = "json") -> None:
    """Idempotently configure root and app loggers without duplicating handlers."""
    numeric_level = _resolve_level(level)
    norm_fmt = log_format.strip().lower() if log_format else "json"
    formatter: logging.Formatter = (
        StructuredTextFormatter() if norm_fmt == "text" else StructuredJsonFormatter()
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    tagged_handler: logging.Handler | None = None
    for handler in root_logger.handlers:
        if getattr(handler, _STRUCTURED_HANDLER_ATTR, False):
            tagged_handler = handler
            break

    if tagged_handler is None:
        tagged_handler = logging.StreamHandler(sys.stdout)
        setattr(tagged_handler, _STRUCTURED_HANDLER_ATTR, True)
        root_logger.addHandler(tagged_handler)

    tagged_handler.setLevel(numeric_level)
    tagged_handler.setFormatter(formatter)

    app_logger = logging.getLogger("app")
    app_logger.setLevel(numeric_level)
    app_logger.propagate = True
