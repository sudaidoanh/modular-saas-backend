from __future__ import annotations

from collections.abc import Callable
from typing import cast
from urllib.parse import urlparse

from fastapi import Depends, Header, HTTPException, Query, Request

from app.shared_kernel.domain.constants import (
    RESERVED_SUBDOMAINS,
    AuthRealm,
    ModuleKey,
    Permission,
)
from app.shared_kernel.domain.exceptions import AuthenticationError, NotFoundError
from app.shared_kernel.domain.gateway_registry import get_company_context_resolver
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices, build_cloud_services
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.observability.request_context import (
    set_actor_email,
    set_company_slug,
)
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.infrastructure.security.jwt_service import decode_access_token
from app.shared_kernel.infrastructure.security.principal_repository import (
    SqlAlchemyPrincipalRepository,
)


def _extract_subdomain_from_host(host: str | None) -> str | None:
    if not host:
        return None
    hostname = host.split(":")[0].strip().lower()
    if hostname.endswith(".localhost"):
        sub = hostname[: -len(".localhost")]
        if sub and "." not in sub and sub not in RESERVED_SUBDOMAINS:
            return sub
    return None


def resolve_company_slug(
    request: Request,
    x_company_slug: str | None = Header(default=None, alias="X-Company-Slug"),
) -> str:
    if x_company_slug and x_company_slug.strip():
        return x_company_slug.strip().lower()

    origin = request.headers.get("origin")
    if origin:
        sub = _extract_subdomain_from_host(urlparse(origin).netloc)
        if sub:
            return sub

    sub = _extract_subdomain_from_host(request.headers.get("host"))
    if sub:
        return sub

    raise HTTPException(
        status_code=400,
        detail=(
            "Company subdomain could not be resolved. "
            "Access via <company-slug>.localhost or pass X-Company-Slug."
        ),
    )


def _load_company_context(slug: str, request: Request | None = None) -> CompanyContext:
    try:
        ctx = get_company_context_resolver().get_company_by_slug(slug)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if ctx is None:
        raise HTTPException(status_code=404, detail=f"Company '{slug}' not found")
    set_company_slug(ctx.slug)
    if request is not None:
        request.state.company_slug = ctx.slug
    return ctx


def get_company_context(
    slug: str = Depends(resolve_company_slug),
    request: Request = cast(Request, None),
) -> CompanyContext:
    return _load_company_context(slug, request)


def resolve_company_slug_with_query(
    request: Request,
    company: str | None = Query(default=None),
    x_company_slug: str | None = Header(default=None, alias="X-Company-Slug"),
) -> str:
    if company and company.strip():
        return company.strip().lower()
    return resolve_company_slug(request, x_company_slug=x_company_slug)


def get_company_context_with_query(
    slug: str = Depends(resolve_company_slug_with_query),
    request: Request = cast(Request, None),
) -> CompanyContext:
    return _load_company_context(slug, request)


def get_current_principal(
    authorization: str | None = Header(default=None),
    request: Request = cast(Request, None),
) -> AuthPrincipal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer authentication token")
    token = authorization.split(" ", 1)[1].strip()
    try:
        decoded = decode_access_token(token)
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    principal = SqlAlchemyPrincipalRepository().load_principal(decoded.user_id)
    if principal is None:
        raise HTTPException(status_code=401, detail="User account no longer exists")
    if decoded.realm != principal.realm:
        raise HTTPException(status_code=401, detail="Token realm no longer matches account")
    set_actor_email(principal.email)
    if request is not None:
        request.state.actor_email = principal.email
    return principal


def require_platform_admin(
    principal: AuthPrincipal = Depends(get_current_principal),
) -> AuthPrincipal:
    if not (principal.is_platform_admin and principal.realm == AuthRealm.PLATFORM):
        msg = (
            "Platform Super-Admin permission required "
            "(tenant accounts are isolated from platform console)"
        )
        raise HTTPException(status_code=403, detail=msg)
    return principal


def require_company_permission(permission: Permission) -> Callable[..., AuthPrincipal]:
    def _checker(
        ctx: CompanyContext = Depends(get_company_context),
        principal: AuthPrincipal = Depends(get_current_principal),
    ) -> AuthPrincipal:
        if principal.is_platform_admin or principal.realm != AuthRealm.TENANT:
            msg = (
                "Platform accounts are isolated from tenant workspaces "
                "and cannot access tenant data"
            )
            raise HTTPException(status_code=403, detail=msg)
        if not principal.memberships:
            msg = (
                "Forbidden: no active company membership (account may have expired or been revoked)"
            )
            raise HTTPException(status_code=403, detail=msg)
        if not principal.can(ctx.slug, permission):
            role = principal.role_for_company(ctx.slug)
            role_val = role.value if role else "none"
            msg = f"Forbidden: role '{role_val}' lacks '{permission.value}' on company '{ctx.slug}'"
            raise HTTPException(status_code=403, detail=msg)
        return principal

    return _checker


def require_module_enabled(module: ModuleKey) -> Callable[..., CompanyContext]:
    """Subscription entitlement guard: blocks access if company plan does not include module."""

    def _checker(ctx: CompanyContext = Depends(get_company_context)) -> CompanyContext:
        if not ctx.has_module(module):
            msg = (
                f"Module '{module.value}' is not enabled on plan '{ctx.plan_code}'. "
                "Upgrade your company subscription to unlock this module."
            )
            raise HTTPException(status_code=402, detail=msg)
        return ctx

    return _checker


def enforce_branch_scope(
    principal: AuthPrincipal, company_slug: str, target_branch_id: str | None
) -> str | None:
    if principal.is_platform_admin:
        raise HTTPException(403, detail="Platform accounts are isolated from tenant workspaces")
    scope = principal.branch_scope_for(company_slug)
    if scope is None:
        return target_branch_id
    if target_branch_id is None:
        return scope
    if str(target_branch_id) != str(scope):
        msg = (
            f"Forbidden: user is scoped to branch '{scope}' "
            f"and cannot access branch '{target_branch_id}'"
        )
        raise HTTPException(status_code=403, detail=msg)
    return scope


def get_cloud_services() -> CloudServices:
    return build_cloud_services()


def get_mail_adapter() -> SmtpMailAdapter:
    return SmtpMailAdapter()


def get_payment_gateway() -> SandboxPaymentGateway:
    return SandboxPaymentGateway()
