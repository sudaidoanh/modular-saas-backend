from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text

from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import AuthenticationError, DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, MembershipClaim
from app.shared_kernel.infrastructure.db.session import control_session
from app.shared_kernel.infrastructure.security.jwt_service import (
    create_access_token,
    verify_password,
)
from app.shared_kernel.presentation.dependencies import get_current_principal
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/auth", tags=["identity"])


class LoginRequest(BaseModel):
    email: str
    password: str


def authenticate_user(email: str, password: str) -> dict[str, Any]:
    with control_session() as conn:
        user = (
            conn.execute(
                text(
                    "SELECT id, email, full_name, password_hash, is_platform_admin "
                    "FROM public.users WHERE lower(email) = lower(:email)"
                ),
                {"email": email.strip()},
            )
            .mappings()
            .first()
        )
        if not user or not verify_password(password, str(user["password_hash"])):
            raise AuthenticationError("Invalid email or password")

        rows = (
            conn.execute(
                text(
                    "SELECT c.slug, m.role, m.branch_id "
                    "FROM public.company_memberships m "
                    "JOIN public.companies c ON c.id = m.company_id "
                    "WHERE m.user_id = :uid"
                ),
                {"uid": user["id"]},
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
    principal = AuthPrincipal(
        user_id=user["id"],
        email=str(user["email"]),
        full_name=str(user["full_name"]),
        is_platform_admin=bool(user["is_platform_admin"]),
        memberships=memberships,
    )
    return {
        "access_token": create_access_token(principal),
        "token_type": "bearer",
        "user": _serialize_principal(principal),
    }


def _serialize_principal(p: AuthPrincipal) -> dict[str, Any]:
    return {
        "id": str(p.user_id),
        "email": p.email,
        "full_name": p.full_name,
        "is_platform_admin": p.is_platform_admin,
        "memberships": {
            slug: {"role": c.role.value, "branch_id": c.branch_id}
            for slug, c in p.memberships.items()
        },
    }


@router.post("/login")
def login(body: LoginRequest) -> dict[str, Any]:
    try:
        return authenticate_user(body.email, body.password)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/me")
def me(principal: AuthPrincipal = Depends(get_current_principal)) -> dict[str, Any]:
    return _serialize_principal(principal)
