from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

from app.shared_kernel.domain.rules import (
    REQUEST_ID_HEADER as REQUEST_ID_HEADER,
)
from app.shared_kernel.domain.rules import (
    SAFE_REQUEST_ID_RE as SAFE_REQUEST_ID_RE,
)

_request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
_company_slug_var: ContextVar[str | None] = ContextVar("company_slug", default=None)
_actor_email_var: ContextVar[str | None] = ContextVar("actor_email", default=None)


def sanitize_or_generate_request_id(raw: str | None) -> str:
    """Return a sanitized client request_id if valid, otherwise generate a fresh UUID4."""
    if raw is not None:
        cleaned = raw.strip()
        if SAFE_REQUEST_ID_RE.match(cleaned):
            return cleaned
    return str(uuid.uuid4())


def get_request_id() -> str | None:
    return _request_id_var.get()


def set_request_id(value: str | None) -> Token[str | None]:
    return _request_id_var.set(value)


def get_company_slug() -> str | None:
    return _company_slug_var.get()


def set_company_slug(value: str | None) -> Token[str | None]:
    cleaned = value.strip().lower() if value and value.strip() else None
    return _company_slug_var.set(cleaned)


def get_actor_email() -> str | None:
    return _actor_email_var.get()


def set_actor_email(value: str | None) -> Token[str | None]:
    cleaned = value.strip().lower() if value and value.strip() else None
    return _actor_email_var.set(cleaned)


@contextmanager
def bind_request_context(
    *,
    request_id: str | None = None,
    company_slug: str | None = None,
    actor_email: str | None = None,
) -> Iterator[str]:
    """Bind request_id (plus optional tenant/actor metadata) into ContextVars and reset cleanly."""
    if request_id is not None:
        effective_request_id = sanitize_or_generate_request_id(request_id)
    else:
        existing = _request_id_var.get()
        effective_request_id = (
            existing if existing and SAFE_REQUEST_ID_RE.match(existing) else str(uuid.uuid4())
        )

    req_token = _request_id_var.set(effective_request_id)
    slug_token = (
        set_company_slug(company_slug)
        if company_slug is not None
        else _company_slug_var.set(_company_slug_var.get())
    )
    actor_token = (
        set_actor_email(actor_email)
        if actor_email is not None
        else _actor_email_var.set(_actor_email_var.get())
    )

    try:
        yield effective_request_id
    finally:
        _actor_email_var.reset(actor_token)
        _company_slug_var.reset(slug_token)
        _request_id_var.reset(req_token)
