from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlparse
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import RESERVED_SUBDOMAINS, ModuleKey, Permission, Role
from app.shared_kernel.domain.exceptions import AuthenticationError, NotFoundError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext, MembershipClaim
from app.shared_kernel.infrastructure.cloud.factory import CloudServices, build_cloud_services
from app.shared_kernel.infrastructure.db.session import control_session
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.infrastructure.security.jwt_service import decode_access_token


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


def get_company_context(slug: str = Depends(resolve_company_slug)) -> CompanyContext:
    try:
        return SqlAlchemyCompanyRepository().get_active_company_by_slug(slug)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def get_current_principal(authorization: str | None = Header(default=None)) -> AuthPrincipal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer authentication token")
    token = authorization.split(" ", 1)[1].strip()
    try:
        decoded = decode_access_token(token)
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    with control_session() as conn:
        user = (
            conn.execute(
                text(
                    "SELECT id, email, full_name, is_platform_admin "
                    "FROM public.users WHERE id = :uid"
                ),
                {"uid": decoded.user_id},
            )
            .mappings()
            .first()
        )
        if not user:
            raise HTTPException(status_code=401, detail="User account no longer exists")

        rows = (
            conn.execute(
                text(
                    "SELECT c.slug, m.role, m.branch_id "
                    "FROM public.company_memberships m "
                    "JOIN public.companies c ON c.id = m.company_id "
                    "WHERE m.user_id = :uid"
                ),
                {"uid": decoded.user_id},
            )
            .mappings()
            .all()
        )

    memberships = {
        str(r["slug"]): MembershipClaim(
            role=Role(str(r["role"])),
            branch_id=str(r["branch_id"]) if r["branch_id"] else None,
        )
        for r in rows
    }
    return AuthPrincipal(
        user_id=UUID(str(user["id"])),
        email=str(user["email"]),
        full_name=str(user["full_name"]),
        is_platform_admin=bool(user["is_platform_admin"]),
        memberships=memberships,
    )


def require_platform_admin(
    principal: AuthPrincipal = Depends(get_current_principal),
) -> AuthPrincipal:
    if not principal.is_platform_admin:
        raise HTTPException(status_code=403, detail="Platform Super-Admin permission required")
    return principal


def require_company_permission(permission: Permission) -> Callable[..., AuthPrincipal]:
    def _checker(
        ctx: CompanyContext = Depends(get_company_context),
        principal: AuthPrincipal = Depends(get_current_principal),
    ) -> AuthPrincipal:
        if not principal.can(ctx.slug, permission):
            role = principal.role_for_company(ctx.slug)
            raise HTTPException(
                status_code=403,
                detail=(
                    f"Forbidden: role '{role.value if role else 'none'}' lacks "
                    f"'{permission.value}' on company '{ctx.slug}'"
                ),
            )
        return principal

    return _checker


def require_module_enabled(module: ModuleKey) -> Callable[..., CompanyContext]:
    """Subscription entitlement guard: blocks access if company plan does not include module."""

    def _checker(ctx: CompanyContext = Depends(get_company_context)) -> CompanyContext:
        if not ctx.has_module(module):
            raise HTTPException(
                status_code=402,
                detail=(
                    f"Module '{module.value}' is not enabled on plan '{ctx.plan_code}'. "
                    "Upgrade your company subscription to unlock this module."
                ),
            )
        return ctx

    return _checker


def enforce_branch_scope(
    principal: AuthPrincipal,
    company_slug: str,
    target_branch_id: str | None,
) -> str | None:
    scope = principal.branch_scope_for(company_slug)
    if scope is None:
        return target_branch_id
    if target_branch_id is None:
        return scope
    if str(target_branch_id) != str(scope):
        raise HTTPException(
            status_code=403,
            detail=(
                f"Forbidden: user is scoped to branch '{scope}' and "
                f"cannot access branch '{target_branch_id}'"
            ),
        )
    return scope


def get_cloud_services() -> CloudServices:
    return build_cloud_services()


def get_mail_adapter() -> SmtpMailAdapter:
    return SmtpMailAdapter()


def get_payment_gateway() -> SandboxPaymentGateway:
    return SandboxPaymentGateway()
