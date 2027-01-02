from __future__ import annotations

from contextlib import AbstractContextManager

from app.shared_kernel.infrastructure.observability.request_context import (
    bind_request_context,
    get_actor_email,
    get_company_slug,
    get_request_id,
    sanitize_or_generate_request_id,
)


class RequestContextAdapter:
    """Adapter exposing ContextVar request-context helpers as RequestContextPort."""

    def get_request_id(self) -> str | None:
        return get_request_id()

    def get_company_slug(self) -> str | None:
        return get_company_slug()

    def get_actor_email(self) -> str | None:
        return get_actor_email()

    def sanitize_or_generate_request_id(self, raw: str | None) -> str:
        return sanitize_or_generate_request_id(raw)

    def bind_request_context(
        self,
        *,
        request_id: str | None = None,
        company_slug: str | None = None,
        actor_email: str | None = None,
    ) -> AbstractContextManager[str]:
        return bind_request_context(
            request_id=request_id,
            company_slug=company_slug,
            actor_email=actor_email,
        )
