from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from app.organization.identity.infrastructure.repository import SqlAlchemyIdentityRepository
from app.shared_kernel.domain.value_objects import AuthPrincipal


def get_user_by_id(
    user_id: UUID,
    *,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return SqlAlchemyIdentityRepository().get_user_by_id(user_id, conn=conn)


def get_users_by_ids(
    user_ids: Sequence[UUID],
    *,
    conn: Connection | None = None,
) -> dict[UUID, dict[str, Any]]:
    return SqlAlchemyIdentityRepository().get_users_by_ids(user_ids, conn=conn)


def get_user_by_email(
    email: str,
    *,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return SqlAlchemyIdentityRepository().get_user_by_email(email, conn=conn)


def load_principal_by_user_id(user_id: UUID) -> AuthPrincipal | None:
    return SqlAlchemyIdentityRepository().load_principal_by_user_id(user_id)


get_principal_by_user_id = load_principal_by_user_id


def list_company_members_brief(
    company_id: UUID,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyIdentityRepository().list_company_members_brief(company_id, conn=conn)


def upsert_temp_maintenance_membership(
    company_id: UUID,
    *,
    email: str,
    full_name: str,
    password_hash: str,
    expires_at: datetime,
    notes: str = "",
    conn: Connection | None = None,
) -> dict[str, Any]:
    return SqlAlchemyIdentityRepository().upsert_temp_maintenance_membership(
        company_id,
        email=email,
        full_name=full_name,
        password_hash=password_hash,
        expires_at=expires_at,
        notes=notes,
        conn=conn,
    )


def revoke_temp_maintenance_membership(
    company_id: UUID,
    user_id: UUID,
    *,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return SqlAlchemyIdentityRepository().revoke_temp_maintenance_membership(
        company_id,
        user_id,
        conn=conn,
    )


def list_temp_maintenance_memberships(
    company_id: UUID,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyIdentityRepository().list_temp_maintenance_memberships(company_id, conn=conn)


def list_active_company_members(
    company_id: UUID,
    *,
    exclude_temp_maintenance: bool = False,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyIdentityRepository().list_active_company_members(
        company_id,
        exclude_temp_maintenance=exclude_temp_maintenance,
        conn=conn,
    )


def get_active_company_member(
    company_id: UUID,
    user_id: UUID,
    *,
    exclude_temp_maintenance: bool = False,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return SqlAlchemyIdentityRepository().get_active_company_member(
        company_id,
        user_id,
        exclude_temp_maintenance=exclude_temp_maintenance,
        conn=conn,
    )


def update_temp_maintenance_expiry(
    company_id: UUID,
    user_id: UUID,
    *,
    expires_at: datetime,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return SqlAlchemyIdentityRepository().update_temp_maintenance_expiry(
        company_id,
        user_id,
        expires_at=expires_at,
        conn=conn,
    )


def get_company_membership(
    company_id: UUID,
    user_id: UUID,
    *,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return SqlAlchemyIdentityRepository().get_company_membership(
        company_id,
        user_id,
        conn=conn,
    )


def list_platform_admins(
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyIdentityRepository().list_platform_admins(conn=conn)
