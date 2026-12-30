from __future__ import annotations

import re
from dataclasses import dataclass, field
from uuid import UUID

from app.shared_kernel.domain.constants import AuthRealm, ModuleKey, Permission, Role

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.PLATFORM_ADMIN: frozenset({Permission.PLATFORM_MANAGE}),
    Role.COMPANY_OWNER: frozenset(p for p in Permission if p != Permission.PLATFORM_MANAGE),
    Role.BRANCH_MANAGER: frozenset(
        {
            Permission.DASHBOARD_VIEW,
            Permission.BRANCHES_MANAGE,
            Permission.CATALOG_READ,
            Permission.CATALOG_WRITE,
            Permission.ORDERS_READ,
            Permission.ORDERS_MANAGE,
            Permission.ACCOUNTING_READ,
            Permission.HRM_READ,
            Permission.HRM_WRITE,
            Permission.LOOKUP_MANAGE,
            Permission.BLOG_WRITE,
            Permission.LAYOUT_WRITE,
            Permission.JOBS_IMPORT,
            Permission.JOBS_EXPORT,
            Permission.ISOLATION_INSPECT,
        }
    ),
    Role.ACCOUNTANT: frozenset(
        {
            Permission.DASHBOARD_VIEW,
            Permission.COMPANY_BILLING,
            Permission.ORDERS_READ,
            Permission.ACCOUNTING_READ,
            Permission.ACCOUNTING_WRITE,
            Permission.HRM_READ,
            Permission.JOBS_EXPORT,
        }
    ),
    Role.SELLER: frozenset(
        {
            Permission.DASHBOARD_VIEW,
            Permission.CATALOG_READ,
            Permission.CATALOG_WRITE,
            Permission.ORDERS_READ,
            Permission.ORDERS_MANAGE,
            Permission.JOBS_IMPORT,
        }
    ),
    Role.CUSTOMER_SERVICE: frozenset(
        {
            Permission.DASHBOARD_VIEW,
            Permission.CATALOG_READ,
            Permission.ORDERS_READ,
            Permission.ORDERS_MANAGE,
            Permission.JOBS_EXPORT,
        }
    ),
    Role.MAINTENANCE_TECH: frozenset(
        {
            Permission.DASHBOARD_VIEW,
            Permission.MAINTENANCE_TRACE,
        }
    ),
}


def schema_name_for_company(slug: str) -> str:
    if not SLUG_PATTERN.match(slug):
        raise ValueError(f"Invalid company slug '{slug}': must match {SLUG_PATTERN.pattern}")
    return f"company_{slug.replace('-', '_')}"


def permissions_for_role(role: Role) -> frozenset[Permission]:
    return ROLE_PERMISSIONS[role]


def has_permission(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]


@dataclass(frozen=True)
class CompanyContext:
    company_id: UUID
    slug: str
    name: str
    industry: str
    schema_name: str
    plan_code: str
    max_branches: int
    enabled_modules: frozenset[ModuleKey]
    owner_email: str

    def has_module(self, module: ModuleKey) -> bool:
        return module in self.enabled_modules


@dataclass(frozen=True)
class MembershipClaim:
    role: Role
    branch_id: str | None = None
    is_temp_maintenance: bool = False
    expires_at: str | None = None


@dataclass(frozen=True)
class AuthPrincipal:
    user_id: UUID
    email: str
    full_name: str
    is_platform_admin: bool
    memberships: dict[str, MembershipClaim] = field(default_factory=dict)

    @property
    def realm(self) -> AuthRealm:
        return AuthRealm.PLATFORM if self.is_platform_admin else AuthRealm.TENANT

    def role_for_company(self, company_slug: str) -> Role | None:
        if self.is_platform_admin:
            return None
        claim = self.memberships.get(company_slug)
        return claim.role if claim else None

    def branch_scope_for(self, company_slug: str) -> str | None:
        if self.is_platform_admin:
            return None
        claim = self.memberships.get(company_slug)
        return claim.branch_id if claim else None

    def can(self, company_slug: str, permission: Permission) -> bool:
        if self.is_platform_admin:
            return False
        role = self.role_for_company(company_slug)
        if role is None:
            return False
        return has_permission(role, permission)
