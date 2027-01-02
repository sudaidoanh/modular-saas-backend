from __future__ import annotations

from app.shared_kernel.domain.value_objects import AuthPrincipal
from app.shared_kernel.infrastructure.security.jwt_service import (
    create_access_token,
    create_customer_portal_token,
    decode_access_token,
    decode_customer_portal_token,
)


class JwtTokenServiceAdapter:
    """Adapter exposing JWT helper functions as TokenServicePort."""

    def create_access_token(self, principal: AuthPrincipal) -> str:
        return create_access_token(principal)

    def decode_access_token(self, token: str) -> AuthPrincipal:
        return decode_access_token(token)

    def create_customer_portal_token(
        self,
        company_slug: str,
        email: str,
        expire_minutes: int = 60,
    ) -> str:
        return create_customer_portal_token(
            company_slug,
            email,
            expire_minutes=expire_minutes,
        )

    def decode_customer_portal_token(self, token: str) -> tuple[str, str]:
        return decode_customer_portal_token(token)
