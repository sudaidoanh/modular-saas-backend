from __future__ import annotations

from typing import Any

from app.shared_kernel.domain.constants import AuthRealm
from app.shared_kernel.domain.exceptions import AuthorizationError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal


def serialize_principal(principal: AuthPrincipal) -> dict[str, Any]:
    return {
        "id": str(principal.user_id),
        "email": principal.email,
        "full_name": principal.full_name,
        "is_platform_admin": principal.is_platform_admin,
        "realm": principal.realm.value,
        "memberships": (
            {}
            if principal.is_platform_admin
            else {
                slug: {
                    "role": claim.role.value,
                    "branch_id": claim.branch_id,
                    "is_temp_maintenance": claim.is_temp_maintenance,
                    "expires_at": claim.expires_at,
                }
                for slug, claim in principal.memberships.items()
            }
        ),
    }


def validate_login_realm(auth_realm: str | None) -> str | None:
    norm_realm = auth_realm.strip().lower() if auth_realm and auth_realm.strip() else None
    if norm_realm is not None and norm_realm not in {
        AuthRealm.PLATFORM.value,
        AuthRealm.TENANT.value,
    }:
        raise ValidationError(f"Unsupported auth realm '{auth_realm}'")
    return norm_realm


def assert_login_realm_allowed(
    user_data: dict[str, Any],
    *,
    norm_realm: str | None,
    norm_company_slug: str | None,
) -> None:
    is_platform = bool(user_data.get("is_platform_admin", False))
    if norm_realm == AuthRealm.PLATFORM.value and not is_platform:
        raise AuthorizationError("Tenant accounts cannot sign in to the Platform console")
    if norm_realm == AuthRealm.TENANT.value:
        if is_platform:
            raise AuthorizationError("Platform accounts cannot sign in to tenant workspaces")
        memberships = user_data.get("memberships") or {}
        if norm_company_slug and norm_company_slug not in memberships:
            raise AuthorizationError("Account does not belong to this tenant workspace")
