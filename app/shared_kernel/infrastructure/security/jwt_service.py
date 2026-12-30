from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt

from app.shared_kernel.domain.constants import AuthRealm, Role
from app.shared_kernel.domain.exceptions import AuthenticationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, MembershipClaim
from app.shared_kernel.infrastructure.config import get_settings


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return f"pbkdf2_sha256$200000${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iters_s, salt, hex_digest = stored_hash.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters_s)
        )
        return hmac.compare_digest(dk.hex(), hex_digest)
    except Exception:
        return False


# Precomputed hash used on unknown-email logins to equalize PBKDF2 timing (OWASP A07)
DUMMY_PASSWORD_HASH: str = hash_password("dummy-timing-equalization-secret")


def create_access_token(principal: AuthPrincipal) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "token_use": "access",
        "sub": str(principal.user_id),
        "email": principal.email,
        "full_name": principal.full_name,
        "is_platform_admin": principal.is_platform_admin,
        "realm": principal.realm.value,
        "memberships": (
            {}
            if principal.is_platform_admin
            else {
                slug: {"role": claim.role.value, "branch_id": claim.branch_id}
                for slug, claim in principal.memberships.items()
            }
        ),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_expire_minutes)).timestamp()),
    }
    return str(jwt.encode(payload, settings.jwt_secret, algorithm="HS256"))


def decode_access_token(token: str) -> AuthPrincipal:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except Exception as exc:
        raise AuthenticationError(f"Invalid or expired token: {exc}") from exc

    token_use = payload.get("token_use")
    if token_use != "access":
        if token_use == "customer_portal":
            raise AuthenticationError("Customer portal tokens cannot access admin APIs")
        raise AuthenticationError(f"Invalid access token use: '{token_use}'")

    is_platform_admin = bool(payload.get("is_platform_admin", False))
    raw_realm = payload.get("realm")
    if raw_realm is not None:
        try:
            parsed_realm = AuthRealm(str(raw_realm))
        except ValueError as exc:
            raise AuthenticationError(f"Invalid access token realm: '{raw_realm}'") from exc
        expected_realm = AuthRealm.PLATFORM if is_platform_admin else AuthRealm.TENANT
        if parsed_realm != expected_realm:
            raise AuthenticationError(
                f"Token realm '{parsed_realm.value}' does not match principal type"
            )

    try:
        raw_memberships: dict[str, dict[str, Any]] = (
            {} if is_platform_admin else (payload.get("memberships") or {})
        )
        return AuthPrincipal(
            user_id=UUID(str(payload["sub"])),
            email=str(payload["email"]),
            full_name=str(payload["full_name"]),
            is_platform_admin=is_platform_admin,
            memberships={
                slug: MembershipClaim(
                    role=Role(str(data["role"])),
                    branch_id=str(data["branch_id"]) if data.get("branch_id") else None,
                )
                for slug, data in raw_memberships.items()
            },
        )
    except Exception as exc:
        raise AuthenticationError(f"Invalid or expired token: {exc}") from exc


def create_customer_portal_token(
    company_slug: str,
    email: str,
    expire_minutes: int = 60,
) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "token_use": "customer_portal",
        "company_slug": company_slug.strip().lower(),
        "email": email.strip().lower(),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expire_minutes)).timestamp()),
    }
    return str(jwt.encode(payload, settings.jwt_secret, algorithm="HS256"))


def decode_customer_portal_token(token: str) -> tuple[str, str]:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except Exception as exc:
        raise AuthenticationError(f"Invalid or expired customer portal token: {exc}") from exc

    if payload.get("token_use") != "customer_portal":
        raise AuthenticationError("Invalid customer portal token type")

    company_slug = str(payload.get("company_slug") or "").strip().lower()
    email = str(payload.get("email") or "").strip().lower()
    if not company_slug or not email:
        raise AuthenticationError("Malformed customer portal token")
    return company_slug, email
