from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext, MembershipClaim
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.security.jwt_service import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    hash_password,
    verify_password,
)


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


def _parse_company_role(role: str) -> Role:
    try:
        parsed = Role(role)
    except ValueError as exc:
        raise ValidationError(f"Unsupported company role '{role}'") from exc
    if parsed == Role.PLATFORM_ADMIN:
        raise ValidationError("Cannot assign platform_admin role via company team management")
    if parsed == Role.MAINTENANCE_TECH:
        raise ValidationError(
            "Temporary maintenance accounts must be provisioned via Trace & Maintain"
        )
    return parsed


class SqlAlchemyIdentityRepository:
    def authenticate(self, email: str, password: str) -> dict[str, Any]:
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
            if not user:
                verify_password(password, DUMMY_PASSWORD_HASH)
                raise AuthenticationError("Invalid email or password")
            if not verify_password(password, str(user["password_hash"])):
                raise AuthenticationError("Invalid email or password")

            is_platform_admin = bool(user["is_platform_admin"])
            if is_platform_admin:
                memberships: dict[str, MembershipClaim] = {}
            else:
                rows = (
                    conn.execute(
                        text(
                            "SELECT c.slug, m.role, m.branch_id, m.is_temp_maintenance, "
                            "m.expires_at, m.revoked_at, "
                            "(m.revoked_at IS NOT NULL OR "
                            "(m.expires_at IS NOT NULL AND m.expires_at <= NOW())) "
                            "AS is_inactive "
                            "FROM public.company_memberships m "
                            "JOIN public.companies c ON c.id = m.company_id "
                            "WHERE m.user_id = :uid"
                        ),
                        {"uid": user["id"]},
                    )
                    .mappings()
                    .all()
                )
                active_rows = [r for r in rows if not bool(r["is_inactive"])]
                has_expired_or_revoked_temp = any(
                    bool(r["is_temp_maintenance"]) and bool(r["is_inactive"]) for r in rows
                )
                if not active_rows and has_expired_or_revoked_temp:
                    raise AuthenticationError(
                        "Temporary maintenance account has expired or been revoked"
                    )
                memberships = {
                    str(r["slug"]): MembershipClaim(
                        role=Role(str(r["role"])),
                        branch_id=str(r["branch_id"]) if r["branch_id"] else None,
                        is_temp_maintenance=bool(r["is_temp_maintenance"]),
                        expires_at=r["expires_at"].isoformat() if r["expires_at"] else None,
                    )
                    for r in active_rows
                }

        principal = AuthPrincipal(
            user_id=user["id"],
            email=str(user["email"]),
            full_name=str(user["full_name"]),
            is_platform_admin=is_platform_admin,
            memberships=memberships,
        )
        return {
            "access_token": create_access_token(principal),
            "token_type": "bearer",
            "user": serialize_principal(principal),
        }

    def change_password(
        self, user_id: UUID, current_password: str, new_password: str
    ) -> dict[str, str]:
        with control_session() as conn:
            user = (
                conn.execute(
                    text("SELECT password_hash FROM public.users WHERE id = :uid"),
                    {"uid": user_id},
                )
                .mappings()
                .first()
            )
            if not user or not verify_password(current_password, str(user["password_hash"])):
                raise AuthenticationError("Current password is incorrect")

            conn.execute(
                text("UPDATE public.users SET password_hash = :ph WHERE id = :uid"),
                {"ph": hash_password(new_password), "uid": user_id},
            )
        return {"status": "password_updated"}

    def _load_branch_map(self, ctx: CompanyContext) -> dict[str, str]:
        with company_session(ctx) as conn:
            rows = conn.execute(text("SELECT id, name FROM branches")).mappings().all()
        return {str(r["id"]): str(r["name"]) for r in rows}

    def _resolve_active_branch(self, ctx: CompanyContext, branch_id: str) -> tuple[UUID, str]:
        try:
            branch_uuid = UUID(branch_id)
        except ValueError as exc:
            raise ValidationError(f"Invalid branch_id '{branch_id}'") from exc

        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text("SELECT id, name FROM branches WHERE id = :bid AND is_active = TRUE"),
                    {"bid": branch_uuid},
                )
                .mappings()
                .first()
            )
        if not row:
            raise ValidationError(f"Active branch '{branch_id}' not found in company '{ctx.slug}'")
        return UUID(str(row["id"])), str(row["name"])

    @staticmethod
    def _serialize_member(
        *,
        user_id: UUID,
        email: str,
        full_name: str,
        role: str,
        branch_id: UUID | None,
        branch_name: str | None,
    ) -> dict[str, Any]:
        return {
            "user_id": str(user_id),
            "email": email,
            "full_name": full_name,
            "role": role,
            "branch_id": str(branch_id) if branch_id else None,
            "branch_name": branch_name,
            "is_active": True,
        }

    def get_team_member(self, ctx: CompanyContext, user_id: UUID) -> dict[str, Any]:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT m.user_id, u.email, u.full_name, m.role, m.branch_id "
                        "FROM public.company_memberships m "
                        "JOIN public.users u ON u.id = m.user_id "
                        "WHERE m.company_id = :cid AND m.user_id = :uid"
                    ),
                    {"cid": ctx.company_id, "uid": user_id},
                )
                .mappings()
                .first()
            )
        if not row:
            raise NotFoundError(f"Team member '{user_id}' not found in company '{ctx.slug}'")
        bid = UUID(str(row["branch_id"])) if row["branch_id"] else None
        branch_name = self._load_branch_map(ctx).get(str(bid)) if bid else None
        return self._serialize_member(
            user_id=UUID(str(row["user_id"])),
            email=str(row["email"]),
            full_name=str(row["full_name"]),
            role=str(row["role"]),
            branch_id=bid,
            branch_name=branch_name,
        )

    def list_team(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        branch_map = self._load_branch_map(ctx)
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT m.user_id, u.email, u.full_name, m.role, m.branch_id "
                        "FROM public.company_memberships m "
                        "JOIN public.users u ON u.id = m.user_id "
                        "WHERE m.company_id = :cid "
                        "ORDER BY m.created_at ASC, u.email ASC"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .all()
            )

        members: list[dict[str, Any]] = []
        for r in rows:
            bid = UUID(str(r["branch_id"])) if r["branch_id"] else None
            members.append(
                self._serialize_member(
                    user_id=UUID(str(r["user_id"])),
                    email=str(r["email"]),
                    full_name=str(r["full_name"]),
                    role=str(r["role"]),
                    branch_id=bid,
                    branch_name=branch_map.get(str(bid)) if bid else None,
                )
            )
        return members

    def list_team_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        role: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        branch_map = self._load_branch_map(ctx)
        from_clause = "FROM public.company_memberships m JOIN public.users u ON u.id = m.user_id "
        where_clauses = ["m.company_id = :cid"]
        params: dict[str, Any] = {"cid": ctx.company_id}
        clean_role = role.strip() if role else ""
        if clean_role:
            where_clauses.append("m.role = :role_val")
            params["role_val"] = clean_role
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append("(u.email ILIKE :q_email OR u.full_name ILIKE :q_name)")
            params["q_email"] = pattern
            params["q_name"] = pattern

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with control_session() as conn:
            total_count = int(
                conn.execute(text(f"SELECT COUNT(*) {from_clause}{where_sql}"), params).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT m.user_id, u.email, u.full_name, m.role, m.branch_id "
                        f"{from_clause}{where_sql} "
                        "ORDER BY m.created_at ASC, u.email ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )

        members: list[dict[str, Any]] = []
        for r in rows:
            bid = UUID(str(r["branch_id"])) if r["branch_id"] else None
            members.append(
                self._serialize_member(
                    user_id=UUID(str(r["user_id"])),
                    email=str(r["email"]),
                    full_name=str(r["full_name"]),
                    role=str(r["role"]),
                    branch_id=bid,
                    branch_name=branch_map.get(str(bid)) if bid else None,
                )
            )
        return members, total_count

    def invite_member(
        self,
        ctx: CompanyContext,
        *,
        email: str,
        full_name: str,
        password: str,
        role: str,
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        normalized_email = email.strip().lower()
        clean_name = full_name.strip()
        if "@" not in normalized_email:
            raise ValidationError("A valid email address is required")
        if not clean_name:
            raise ValidationError("Full name is required")

        parsed_role = _parse_company_role(role)
        branch_uuid: UUID | None = None
        branch_name: str | None = None
        if branch_id is not None:
            branch_uuid, branch_name = self._resolve_active_branch(ctx, branch_id)

        try:
            with control_session() as conn:
                existing = (
                    conn.execute(
                        text(
                            "SELECT id, email, full_name, is_platform_admin "
                            "FROM public.users WHERE lower(email) = lower(:email)"
                        ),
                        {"email": normalized_email},
                    )
                    .mappings()
                    .first()
                )
                if existing:
                    if bool(existing["is_platform_admin"]):
                        raise ConflictError(
                            "Platform administrator accounts cannot be added to tenant workspaces"
                        )
                    user_id = UUID(str(existing["id"]))
                    membership_rows = (
                        conn.execute(
                            text(
                                "SELECT company_id FROM public.company_memberships "
                                "WHERE user_id = :uid"
                            ),
                            {"uid": user_id},
                        )
                        .mappings()
                        .all()
                    )
                    member_company_ids = {UUID(str(r["company_id"])) for r in membership_rows}
                    if ctx.company_id in member_company_ids:
                        raise ConflictError("User is already a member of this company")
                    if member_company_ids:
                        raise ConflictError("Email is already registered to an existing account")
                    stored_email = str(existing["email"])
                    stored_name = str(existing["full_name"])
                else:
                    user_id = uuid4()
                    stored_email = normalized_email
                    stored_name = clean_name
                    conn.execute(
                        text(
                            "INSERT INTO public.users "
                            "(id, email, full_name, password_hash, is_platform_admin) "
                            "VALUES (:id, :email, :full_name, :password_hash, FALSE)"
                        ),
                        {
                            "id": user_id,
                            "email": stored_email,
                            "full_name": stored_name,
                            "password_hash": hash_password(password),
                        },
                    )

                conn.execute(
                    text(
                        "INSERT INTO public.company_memberships "
                        "(id, user_id, company_id, role, branch_id) "
                        "VALUES (:id, :uid, :cid, :role, :bid)"
                    ),
                    {
                        "id": uuid4(),
                        "uid": user_id,
                        "cid": ctx.company_id,
                        "role": parsed_role.value,
                        "bid": branch_uuid,
                    },
                )
        except IntegrityError as exc:
            raise ConflictError("User is already a member of this company") from exc

        return self._serialize_member(
            user_id=user_id,
            email=stored_email,
            full_name=stored_name,
            role=parsed_role.value,
            branch_id=branch_uuid,
            branch_name=branch_name,
        )

    def record_invite_audit_and_outbox(
        self,
        ctx: CompanyContext,
        *,
        actor_email: str,
        actor_role: str,
        member: dict[str, Any],
        subject: str,
        body_text: str,
        audit_repo: SqlAlchemyAuditRepository | None = None,
        outbox_repo: SqlAlchemyOutboxRepository | None = None,
    ) -> None:
        audit = audit_repo or SqlAlchemyAuditRepository()
        outbox = outbox_repo or SqlAlchemyOutboxRepository()
        member_branch_uuid = UUID(str(member["branch_id"])) if member["branch_id"] else None
        with company_session(ctx) as conn:
            audit.record_event(
                ctx=ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="team.invite",
                resource_type="team_member",
                resource_id=str(member["user_id"]),
                metadata={
                    "email": str(member["email"]),
                    "role": str(member["role"]),
                    "branch_id": member["branch_id"],
                },
                branch_id=member_branch_uuid,
                conn=conn,
            )
            outbox.enqueue_event(
                ctx=ctx,
                aggregate_type="team_member",
                aggregate_id=str(member["user_id"]),
                event_type="email.team_invite",
                payload={
                    "to_email": str(member["email"]),
                    "subject": subject,
                    "body_text": body_text,
                },
                conn=conn,
            )

    def update_member(
        self,
        ctx: CompanyContext,
        actor_user_id: UUID,
        target_user_id: UUID,
        *,
        role: str | None = None,
        branch_id: str | None = None,
        clear_branch_scope: bool = False,
    ) -> dict[str, Any]:
        if (
            target_user_id == actor_user_id
            and role is not None
            and role != Role.COMPANY_OWNER.value
        ):
            raise ValidationError("Company owner cannot demote themselves")
        if clear_branch_scope and branch_id is not None:
            raise ValidationError("Cannot provide both branch_id and clear_branch_scope=true")

        parsed_role = _parse_company_role(role) if role is not None else None
        validated_branch_id: UUID | None = None
        validated_branch_name: str | None = None
        if branch_id is not None:
            validated_branch_id, validated_branch_name = self._resolve_active_branch(ctx, branch_id)

        with control_session() as conn:
            existing = (
                conn.execute(
                    text(
                        "SELECT m.user_id, u.email, u.full_name, m.role, m.branch_id, "
                        "m.is_temp_maintenance "
                        "FROM public.company_memberships m "
                        "JOIN public.users u ON u.id = m.user_id "
                        "WHERE m.company_id = :cid AND m.user_id = :uid"
                    ),
                    {"cid": ctx.company_id, "uid": target_user_id},
                )
                .mappings()
                .first()
            )
            if not existing:
                raise NotFoundError(
                    f"Team member '{target_user_id}' not found in company '{ctx.slug}'"
                )
            if (
                bool(existing["is_temp_maintenance"])
                or str(existing["role"]) == Role.MAINTENANCE_TECH.value
            ):
                raise ValidationError(
                    "Temporary maintenance accounts must be managed via Trace & Maintain"
                )

            new_role = parsed_role.value if parsed_role is not None else str(existing["role"])
            existing_branch_id = UUID(str(existing["branch_id"])) if existing["branch_id"] else None
            if clear_branch_scope:
                new_branch_id: UUID | None = None
            elif validated_branch_id is not None:
                new_branch_id = validated_branch_id
            else:
                new_branch_id = existing_branch_id

            conn.execute(
                text(
                    "UPDATE public.company_memberships "
                    "SET role = :role, branch_id = :bid "
                    "WHERE company_id = :cid AND user_id = :uid"
                ),
                {
                    "role": new_role,
                    "bid": new_branch_id,
                    "cid": ctx.company_id,
                    "uid": target_user_id,
                },
            )

        branch_name: str | None = None
        if new_branch_id is not None:
            if validated_branch_name is not None:
                branch_name = validated_branch_name
            else:
                branch_name = self._load_branch_map(ctx).get(str(new_branch_id))

        return self._serialize_member(
            user_id=UUID(str(existing["user_id"])),
            email=str(existing["email"]),
            full_name=str(existing["full_name"]),
            role=new_role,
            branch_id=new_branch_id,
            branch_name=branch_name,
        )

    def remove_member(self, ctx: CompanyContext, actor_user_id: UUID, target_user_id: UUID) -> None:
        if target_user_id == actor_user_id:
            raise ValidationError("Cannot revoke your own company membership")

        with control_session() as conn:
            existing = (
                conn.execute(
                    text(
                        "SELECT role, is_temp_maintenance FROM public.company_memberships "
                        "WHERE company_id = :cid AND user_id = :uid"
                    ),
                    {"cid": ctx.company_id, "uid": target_user_id},
                )
                .mappings()
                .first()
            )
            if not existing:
                raise NotFoundError(
                    f"Team member '{target_user_id}' not found in company '{ctx.slug}'"
                )
            if (
                bool(existing["is_temp_maintenance"])
                or str(existing["role"]) == Role.MAINTENANCE_TECH.value
            ):
                raise ValidationError(
                    "Temporary maintenance accounts must be managed via Trace & Maintain"
                )
            conn.execute(
                text(
                    "DELETE FROM public.company_memberships "
                    "WHERE company_id = :cid AND user_id = :uid"
                ),
                {"cid": ctx.company_id, "uid": target_user_id},
            )
