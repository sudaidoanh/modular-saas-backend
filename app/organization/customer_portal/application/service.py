from __future__ import annotations

import logging
import secrets
from typing import Any

from app.organization.customer_portal.domain.ports import CustomerPortalRepositoryPort
from app.organization.customer_portal.domain.rules import (
    hash_customer_otp,
    normalize_customer_portal_email,
    validate_otp_max_failed_attempts,
)
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    RateLimitError,
)
from app.shared_kernel.domain.ports import (
    AppSettingsPort,
    MailPort,
    RateLimiterPort,
    TokenServicePort,
)
from app.shared_kernel.domain.rules import sanitize_log_value
from app.shared_kernel.domain.value_objects import CompanyContext

logger = logging.getLogger(__name__)


class CustomerPortalApplicationService:
    def __init__(
        self,
        repo: CustomerPortalRepositoryPort,
        *,
        mail: MailPort,
        rate_limiter: RateLimiterPort,
        tokens: TokenServicePort,
        settings: AppSettingsPort,
    ) -> None:
        self._repo = repo
        self._mail = mail
        self._rate_limiter = rate_limiter
        self._tokens = tokens
        self._settings = settings

    def request_code(
        self,
        ctx: CompanyContext,
        email: str,
        mail: MailPort | None = None,
    ) -> dict[str, Any]:
        norm_email = normalize_customer_portal_email(email)
        if self._settings.rate_limit_enabled:
            allowed, retry_after = self._rate_limiter.check_and_record(
                "customer_otp_request",
                f"{ctx.slug}:{norm_email}",
                limit=self._settings.otp_rate_limit_max,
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
        code_hash = hash_customer_otp(ctx.company_id, norm_email, code)

        self._repo.store_otp_challenge(ctx, norm_email, code_hash)

        try:
            mailer: MailPort = mail if mail is not None else self._mail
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
        if self._settings.allow_sandbox_otp_hint:
            response["sandbox_otp_hint"] = code
        return response

    def verify_code(self, ctx: CompanyContext, email: str, code: str) -> dict[str, Any]:
        norm_email = normalize_customer_portal_email(email)
        max_attempts = validate_otp_max_failed_attempts(self._settings.otp_max_failed_attempts)
        if self._settings.rate_limit_enabled:
            allowed, retry_after = self._rate_limiter.check_and_record(
                "customer_otp_verify",
                f"{ctx.slug}:{norm_email}",
                limit=self._settings.otp_rate_limit_max,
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

        code_hash = hash_customer_otp(ctx.company_id, norm_email, code.strip())

        if not self._repo.consume_otp_challenge(
            ctx,
            norm_email,
            code_hash,
            max_failed_attempts=max_attempts,
        ):
            logger.warning(
                "security.auth.otp_verify_failed company=%s email=%s",
                sanitize_log_value(ctx.slug),
                sanitize_log_value(norm_email),
            )
            raise AuthenticationError("Invalid or expired verification code")

        return {
            "customer_token": self._tokens.create_customer_portal_token(ctx.slug, norm_email),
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
