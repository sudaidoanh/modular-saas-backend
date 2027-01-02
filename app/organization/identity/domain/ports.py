from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class IdentityRepositoryPort(Protocol):
    def load_principal_by_user_id(
        self,
        user_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> AuthPrincipal | None: ...

    def authenticate(self, email: str, password: str) -> dict[str, Any]: ...

    def change_password(
        self, user_id: UUID, current_password: str, new_password: str
    ) -> dict[str, str]: ...

    def get_team_member(self, ctx: CompanyContext, user_id: UUID) -> dict[str, Any]: ...

    def list_team(self, ctx: CompanyContext) -> list[dict[str, Any]]: ...

    def list_team_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        role: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def invite_member(
        self,
        ctx: CompanyContext,
        *,
        email: str,
        full_name: str,
        password: str,
        role: str,
        branch_id: str | None = None,
    ) -> dict[str, Any]: ...

    def record_invite_audit_and_outbox(
        self,
        ctx: CompanyContext,
        *,
        actor_email: str,
        actor_role: str,
        member: dict[str, Any],
        subject: str,
        body_text: str,
    ) -> None: ...

    def update_member(
        self,
        ctx: CompanyContext,
        actor_user_id: UUID,
        target_user_id: UUID,
        *,
        role: str | None = None,
        branch_id: str | None = None,
        clear_branch_scope: bool = False,
    ) -> dict[str, Any]: ...

    def remove_member(
        self, ctx: CompanyContext, actor_user_id: UUID, target_user_id: UUID
    ) -> None: ...

    def get_user_by_id(
        self,
        user_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def get_users_by_ids(
        self,
        user_ids: Sequence[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]: ...

    def get_user_by_email(
        self,
        email: str,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def list_company_members_brief(
        self,
        company_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def upsert_temp_maintenance_membership(
        self,
        company_id: UUID,
        *,
        email: str,
        full_name: str,
        password_hash: str,
        expires_at: datetime,
        notes: str = "",
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def revoke_temp_maintenance_membership(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def list_temp_maintenance_memberships(
        self,
        company_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_active_company_members(
        self,
        company_id: UUID,
        *,
        exclude_temp_maintenance: bool = False,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def get_active_company_member(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        exclude_temp_maintenance: bool = False,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def update_temp_maintenance_expiry(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        expires_at: datetime,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def get_company_membership(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def list_platform_admins(
        self,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...
