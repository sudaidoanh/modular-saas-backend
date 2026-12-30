from __future__ import annotations

import hashlib
import logging
import secrets
from typing import Any
from uuid import UUID

from app.organization.customer_portal.infrastructure.repository import (
    SqlAlchemyCustomerPortalRepository,
)
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    RateLimitError,
    ValidationError,
)
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.security.jwt_service import create_customer_portal_token
from app.shared_kernel.infrastructure.security.rate_limiter import security_rate_limiter
from app.shared_kernel.infrastructure.security.sanitizers import sanitize_log_value

logger = logging.getLogger(__name__)


def _normalize_email(email: str) -> str:
    norm = email.strip().lower()
    if "@" not in norm or len(norm) < 4:
        raise ValidationError("A valid email address is required")
    return norm


def _hash_otp(company_id: UUID, norm_email: str, code: str) -> str:
    return hashlib.sha256(f"{company_id}:{norm_email}:{code}".encode()).hexdigest()


class CustomerPortalApplicationService:
    def __init__(self, repo: SqlAlchemyCustomerPortalRepository | None = None) -> None:
        self._repo = repo or SqlAlchemyCustomerPortalRepository()

    def request_code(
        self,
        ctx: CompanyContext,
        email: str,
        mail: MailPort | None = None,
    ) -> dict[str, Any]:
        norm_email = _normalize_email(email)
        settings = get_settings()
        if settings.rate_limit_enabled:
            allowed, retry_after = security_rate_limiter.check_and_record(
                "customer_otp_request",
                f"{ctx.slug}:{norm_email}",
                limit=settings.otp_rate_limit_max,
                window_seconds=60,
            )
            if not allowed:
                logger.warning(
                    "security.auth.otp_request_rate_limited company=%s email=%s retry_after=%s",
                    sanitize_log_value(ctx.slug),
                    sanitize_log_value(norm_email),
                    retry_after,
                )
                raise RateLimitError(
                    "Too many verification code requests; please try again later",
                    retry_after_seconds=retry_after,
                )

        code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = _hash_otp(ctx.company_id, norm_email, code)

        self._repo.store_otp_challenge(ctx, norm_email, code_hash)

        try:
            mailer: MailPort = mail or SmtpMailAdapter()
            mailer.send_email(
                to_email=norm_email,
                subject=f"[{ctx.name}] Customer Portal Verification Code: {code}",
                body_text=(
                    f"Hello,\n\n"
                    f"Your one-time verification code for {ctx.name} ({ctx.slug}) is: {code}\n"
                    "This code expires in 10 minutes and can only be used once.\n"
                ),
            )
        except Exception:
            logger.warning(
                "Failed to deliver customer OTP email to %s for company %s",
                sanitize_log_value(norm_email),
                sanitize_log_value(ctx.slug),
            )

        response: dict[str, Any] = {
            "status": "sent",
            "email": norm_email,
            "expires_in_seconds": 600,
        }
        if settings.allow_sandbox_otp_hint:
            response["sandbox_otp_hint"] = code
        return response

    def verify_code(self, ctx: CompanyContext, email: str, code: str) -> dict[str, Any]:
        norm_email = _normalize_email(email)
        settings = get_settings()
        if settings.rate_limit_enabled:
            allowed, retry_after = security_rate_limiter.check_and_record(
                "customer_otp_verify",
                f"{ctx.slug}:{norm_email}",
                limit=settings.otp_rate_limit_max,
                window_seconds=60,
            )
            if not allowed:
                logger.warning(
                    "security.auth.otp_verify_rate_limited company=%s email=%s retry_after=%s",
                    sanitize_log_value(ctx.slug),
                    sanitize_log_value(norm_email),
                    retry_after,
                )
                raise RateLimitError(
                    "Too many verification attempts; please try again later",
                    retry_after_seconds=retry_after,
                )

        code_hash = _hash_otp(ctx.company_id, norm_email, code.strip())

        if not self._repo.consume_otp_challenge(
            ctx,
            norm_email,
            code_hash,
            max_failed_attempts=settings.otp_max_failed_attempts,
        ):
            logger.warning(
                "security.auth.otp_verify_failed company=%s email=%s",
                sanitize_log_value(ctx.slug),
                sanitize_log_value(norm_email),
            )
            raise AuthenticationError("Invalid or expired verification code")

        return {
            "customer_token": create_customer_portal_token(ctx.slug, norm_email),
            "email": norm_email,
            "company_slug": ctx.slug,
        }

    def list_orders(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        return self._repo.list_orders(ctx, customer_email)

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._repo.list_orders_paginated(ctx, customer_email, page=page, page_size=page_size)

    def list_lookups(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        return self._repo.list_lookups(ctx, customer_email)

    def list_lookups_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._repo.list_lookups_paginated(
            ctx, customer_email, page=page, page_size=page_size
        )
