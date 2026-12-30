from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.organization.identity.infrastructure.repository import (
    SqlAlchemyIdentityRepository,
    serialize_principal,
)
from app.shared_kernel.domain.constants import AuthRealm
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    AuthorizationError,
    RateLimitError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from app.shared_kernel.infrastructure.security.rate_limiter import security_rate_limiter
from app.shared_kernel.infrastructure.security.sanitizers import sanitize_log_value

logger = logging.getLogger(__name__)


class IdentityApplicationService:
    def __init__(
        self,
        identity: SqlAlchemyIdentityRepository | None = None,
        audit: SqlAlchemyAuditRepository | None = None,
        outbox: SqlAlchemyOutboxRepository | None = None,
    ) -> None:
        self._identity = identity or SqlAlchemyIdentityRepository()
        self._audit = audit or SqlAlchemyAuditRepository()
        self._outbox = outbox or SqlAlchemyOutboxRepository()

    def login(
        self,
        email: str,
        password: str,
        *,
        client_ip: str = "unknown",
        auth_realm: str | None = None,
        company_slug: str | None = None,
    ) -> dict[str, Any]:
        norm_email = email.strip().lower()
        norm_realm = auth_realm.strip().lower() if auth_realm and auth_realm.strip() else None
        if norm_realm is not None and norm_realm not in {
            AuthRealm.PLATFORM.value,
            AuthRealm.TENANT.value,
        }:
            raise ValidationError(f"Unsupported auth realm '{auth_realm}'")
        norm_company_slug = (
            company_slug.strip().lower() if company_slug and company_slug.strip() else None
        )

        settings = get_settings()
        if settings.rate_limit_enabled:
            allowed, retry_after = security_rate_limiter.check_and_record(
                "auth_login",
                f"{client_ip}:{norm_email}",
                limit=settings.login_rate_limit_max,
                window_seconds=60,
            )
            if not allowed:
                logger.warning(
                    "security.auth.login_rate_limited email=%s client_ip=%s retry_after=%s",
                    sanitize_log_value(norm_email),
                    sanitize_log_value(client_ip),
                    retry_after,
                )
                raise RateLimitError(
                    "Too many login attempts; please try again later",
                    retry_after_seconds=retry_after,
                )

        try:
            auth_result = self._identity.authenticate(email, password)
        except AuthenticationError:
            logger.warning(
                "security.auth.login_failed email=%s client_ip=%s",
                sanitize_log_value(norm_email),
                sanitize_log_value(client_ip),
            )
            raise

        user_data = auth_result["user"]
        is_platform = bool(user_data.get("is_platform_admin", False))
        if norm_realm == AuthRealm.PLATFORM.value and not is_platform:
            raise AuthorizationError("Tenant accounts cannot sign in to the Platform console")
        if norm_realm == AuthRealm.TENANT.value:
            if is_platform:
                raise AuthorizationError("Platform accounts cannot sign in to tenant workspaces")
            memberships = user_data.get("memberships") or {}
            if norm_company_slug and norm_company_slug not in memberships:
                raise AuthorizationError("Account does not belong to this tenant workspace")

        return auth_result

    def get_me(self, principal: AuthPrincipal) -> dict[str, Any]:
        return serialize_principal(principal)

    def change_password(
        self, user_id: UUID, current_password: str, new_password: str
    ) -> dict[str, str]:
        return self._identity.change_password(user_id, current_password, new_password)

    def list_team(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return self._identity.list_team(ctx)

    def list_team_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        role: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._identity.list_team_paginated(
            ctx,
            q=q,
            role=role,
            page=page,
            page_size=page_size,
        )

    def get_team_member(self, ctx: CompanyContext, user_id: UUID) -> dict[str, Any]:
        return self._identity.get_team_member(ctx, user_id)

    def invite_member(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        *,
        email: str,
        full_name: str,
        password: str,
        role: str,
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        member = self._identity.invite_member(
            ctx,
            email=email,
            full_name=full_name,
            password=password,
            role=role,
            branch_id=branch_id,
        )
        scope_text = f" for branch {member['branch_name']}" if member["branch_name"] else ""
        subject = f"Welcome to {ctx.name}"
        body_text = (
            f"Hello {member['full_name']},\n\n"
            f"You have been added to {ctx.name} ({ctx.slug}) as {member['role']}{scope_text}."
        )
        actor_role = principal.role_for_company(ctx.slug)
        self._identity.record_invite_audit_and_outbox(
            ctx,
            actor_email=principal.email,
            actor_role=actor_role.value if actor_role else "",
            member=member,
            subject=subject,
            body_text=body_text,
            audit_repo=self._audit,
            outbox_repo=self._outbox,
        )
        notification_hub.publish_tenant(
            ctx.slug,
            "team.invited",
            "Team Member Invited",
            f"Invited {member['full_name']} ({member['email']}) as {member['role']}.",
            severity="info",
            metadata={
                "user_id": str(member["user_id"]),
                "role": str(member["role"]),
                "branch_id": member["branch_id"],
            },
        )
        return member

    def update_member(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        target_user_id: UUID,
        *,
        role: str | None = None,
        branch_id: str | None = None,
        clear_branch_scope: bool = False,
    ) -> dict[str, Any]:
        member = self._identity.update_member(
            ctx,
            principal.user_id,
            target_user_id,
            role=role,
            branch_id=branch_id,
            clear_branch_scope=clear_branch_scope,
        )
        actor_role = principal.role_for_company(ctx.slug)
        member_branch_uuid = UUID(str(member["branch_id"])) if member["branch_id"] else None
        self._audit.record_event(
            ctx=ctx,
            actor_email=principal.email,
            actor_role=actor_role.value if actor_role else "",
            action="team.update",
            resource_type="team_member",
            resource_id=str(target_user_id),
            metadata={
                "email": str(member["email"]),
                "role": str(member["role"]),
                "branch_id": member["branch_id"],
                "clear_branch_scope": clear_branch_scope,
            },
            branch_id=member_branch_uuid,
        )
        return member

    def remove_member(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        target_user_id: UUID,
    ) -> None:
        self._identity.remove_member(ctx, principal.user_id, target_user_id)
        actor_role = principal.role_for_company(ctx.slug)
        self._audit.record_event(
            ctx=ctx,
            actor_email=principal.email,
            actor_role=actor_role.value if actor_role else "",
            action="team.revoke",
            resource_type="team_member",
            resource_id=str(target_user_id),
            metadata={"target_user_id": str(target_user_id)},
            branch_id=None,
        )
