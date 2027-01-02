from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, delete, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.organization.audit.public import enqueue_outbox_event, record_audit_event
from app.organization.branches.public import get_branch_by_id, get_branches_by_ids
from app.organization.identity.domain.rules import serialize_principal
from app.organization.identity.infrastructure.models import (
    CompanyMembershipModel,
    UserModel,
)
from app.platform.companies.public import get_companies_by_ids
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext, MembershipClaim
from app.shared_kernel.infrastructure.cache.cache_service import (
    cache_service,
    invalidate_after_commit,
)
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    company_session,
    control_read_session,
    control_session,
    narrow_connection,
)
from app.shared_kernel.infrastructure.security.jwt_service import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    hash_password,
    verify_password,
)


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


def _serialize_user_brief(user: UserModel) -> dict[str, Any]:
    return {
        "id": str(user.id),
        "email": str(user.email),
        "full_name": str(user.full_name),
        "is_platform_admin": bool(user.is_platform_admin),
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def _serialize_temp_membership(
    membership: CompanyMembershipModel,
    user: UserModel,
    db_now: datetime,
) -> dict[str, Any]:
    is_revoked = membership.revoked_at is not None
    is_expired = membership.expires_at is not None and membership.expires_at <= db_now
    if is_revoked:
        status = "revoked"
    elif is_expired:
        status = "expired"
    else:
        status = "active"
    return {
        "user_id": str(membership.user_id),
        "email": str(user.email),
        "full_name": str(user.full_name),
        "role": str(membership.role),
        "is_temp_maintenance": bool(membership.is_temp_maintenance),
        "status": status,
        "is_expired": is_expired,
        "is_revoked": is_revoked,
        "expires_at": membership.expires_at.isoformat() if membership.expires_at else None,
        "revoked_at": membership.revoked_at.isoformat() if membership.revoked_at else None,
        "notes": str(membership.notes or ""),
        "created_at": membership.created_at.isoformat() if membership.created_at else None,
    }


def _serialize_principal_cache(principal: AuthPrincipal) -> dict[str, Any]:
    return {
        "user_id": str(principal.user_id),
        "email": principal.email,
        "full_name": principal.full_name,
        "is_platform_admin": principal.is_platform_admin,
        "memberships": {
            slug: {
                "role": claim.role.value,
                "branch_id": claim.branch_id,
                "is_temp_maintenance": claim.is_temp_maintenance,
                "expires_at": claim.expires_at,
            }
            for slug, claim in principal.memberships.items()
        },
    }


def _deserialize_principal_cache(data: Any) -> tuple[AuthPrincipal | None, bool]:
    """Reconstruct AuthPrincipal while enforcing expires_at/revoked_at on every cache hit."""
    if not isinstance(data, dict):
        return None, False
    try:
        user_id = UUID(str(data["user_id"]))
        email = str(data["email"])
        full_name = str(data["full_name"])
        is_platform_admin = bool(data["is_platform_admin"])
        raw_memberships = data.get("memberships") or {}
        if not isinstance(raw_memberships, dict):
            return None, False
    except (KeyError, TypeError, ValueError):
        return None, False

    if is_platform_admin:
        return (
            AuthPrincipal(
                user_id=user_id,
                email=email,
                full_name=full_name,
                is_platform_admin=True,
                memberships={},
            ),
            True,
        )

    now = datetime.now(UTC)
    active_memberships: dict[str, MembershipClaim] = {}
    had_inactive_temp = False
    dropped_any = False

    for slug, raw_claim in raw_memberships.items():
        if not isinstance(raw_claim, dict):
            return None, False
        is_temp = bool(raw_claim.get("is_temp_maintenance", False))
        if raw_claim.get("revoked_at") is not None:
            dropped_any = True
            if is_temp:
                had_inactive_temp = True
            continue
        raw_exp = raw_claim.get("expires_at")
        exp_iso: str | None = None
        if raw_exp is not None:
            try:
                exp_dt = datetime.fromisoformat(str(raw_exp))
            except ValueError:
                return None, False
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=UTC)
            if exp_dt <= now:
                dropped_any = True
                if is_temp:
                    had_inactive_temp = True
                continue
            exp_iso = str(raw_exp)
        try:
            claim_role = Role(str(raw_claim["role"]))
        except (KeyError, ValueError):
            return None, False
        raw_branch = raw_claim.get("branch_id")
        active_memberships[str(slug)] = MembershipClaim(
            role=claim_role,
            branch_id=str(raw_branch) if raw_branch is not None else None,
            is_temp_maintenance=is_temp,
            expires_at=exp_iso,
        )

    if dropped_any:
        cache_service.delete("principal", str(user_id))

    if not active_memberships and had_inactive_temp:
        return None, True

    return (
        AuthPrincipal(
            user_id=user_id,
            email=email,
            full_name=full_name,
            is_platform_admin=False,
            memberships=active_memberships,
        ),
        True,
    )


class SqlAlchemyIdentityRepository:
    @staticmethod
    def _build_memberships_for_user(
        conn: Connection,
        user_id: UUID,
    ) -> tuple[dict[str, MembershipClaim], bool]:
        """Return (active_memberships_by_slug, has_inactive_temp_membership)."""
        db = orm_session(conn)
        rows = db.scalars(
            select(CompanyMembershipModel).where(CompanyMembershipModel.user_id == user_id)
        ).all()
        if not rows:
            return {}, False

        company_ids = [r.company_id for r in rows]
        company_map = get_companies_by_ids(company_ids, active_only=True, conn=conn)
        db_now: datetime = conn.execute(select(func.now())).scalar_one()

        memberships: dict[str, MembershipClaim] = {}
        has_inactive_temp = False

        for r in rows:
            company = company_map.get(r.company_id)
            if company is None or str(company.get("status", "")) != "active":
                continue
            is_inactive = r.revoked_at is not None or (
                r.expires_at is not None and r.expires_at <= db_now
            )
            if is_inactive:
                if bool(r.is_temp_maintenance):
                    has_inactive_temp = True
                continue
            memberships[str(company["slug"])] = MembershipClaim(
                role=Role(str(r.role)),
                branch_id=str(r.branch_id) if r.branch_id else None,
                is_temp_maintenance=bool(r.is_temp_maintenance),
                expires_at=r.expires_at.isoformat() if r.expires_at else None,
            )

        return memberships, has_inactive_temp

    def load_principal_by_user_id(
        self,
        user_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> AuthPrincipal | None:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> AuthPrincipal | None:
            user = orm_session(active_conn).scalar(select(UserModel).where(UserModel.id == user_id))
            if user is None:
                return None

            is_platform_admin = bool(user.is_platform_admin)
            if is_platform_admin:
                memberships: dict[str, MembershipClaim] = {}
            else:
                memberships, has_inactive_temp = self._build_memberships_for_user(
                    active_conn, user.id
                )
                if not memberships and has_inactive_temp:
                    return None

            return AuthPrincipal(
                user_id=user.id,
                email=str(user.email),
                full_name=str(user.full_name),
                is_platform_admin=is_platform_admin,
                memberships=memberships,
            )

        if sa_conn is not None:
            return _query(sa_conn)

        cache_key = str(user_id)
        cached_raw = cache_service.get_json("principal", cache_key)
        if cached_raw is not None:
            cached_principal, is_valid = _deserialize_principal_cache(cached_raw)
            if is_valid:
                return cached_principal

        with control_read_session() as session_conn:
            principal = _query(session_conn)

        if principal is not None:
            cache_service.set_json(
                "principal",
                cache_key,
                _serialize_principal_cache(principal),
                ttl_seconds=get_settings().cache_ttl_principal_seconds,
            )
        return principal

    def authenticate(self, email: str, password: str) -> dict[str, Any]:
        with control_session() as conn:
            user = orm_session(conn).scalar(
                select(UserModel).where(func.lower(UserModel.email) == email.strip().lower())
            )
            if user is None:
                verify_password(password, DUMMY_PASSWORD_HASH)
                raise AuthenticationError("Invalid email or password")
            if not verify_password(password, str(user.password_hash)):
                raise AuthenticationError("Invalid email or password")

            is_platform_admin = bool(user.is_platform_admin)
            if is_platform_admin:
                memberships: dict[str, MembershipClaim] = {}
            else:
                memberships, has_expired_or_revoked_temp = self._build_memberships_for_user(
                    conn, user.id
                )
                if not memberships and has_expired_or_revoked_temp:
                    raise AuthenticationError(
                        "Temporary maintenance account has expired or been revoked"
                    )

        principal = AuthPrincipal(
            user_id=user.id,
            email=str(user.email),
            full_name=str(user.full_name),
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
            db = orm_session(conn)
            stored_hash = db.scalar(select(UserModel.password_hash).where(UserModel.id == user_id))
            if stored_hash is None or not verify_password(current_password, str(stored_hash)):
                raise AuthenticationError("Current password is incorrect")

            db.execute(
                update(UserModel)
                .where(UserModel.id == user_id)
                .values(password_hash=hash_password(new_password))
            )
        return {"status": "password_updated"}

    @staticmethod
    def _resolve_active_branch(ctx: CompanyContext, branch_id: str) -> tuple[UUID, str]:
        try:
            branch_uuid = UUID(branch_id)
        except ValueError as exc:
            raise ValidationError(f"Invalid branch_id '{branch_id}'") from exc

        branch = get_branch_by_id(ctx, branch_uuid)
        if branch is None or not bool(branch.get("is_active", False)):
            raise ValidationError(f"Active branch '{branch_id}' not found in company '{ctx.slug}'")
        return UUID(str(branch["id"])), str(branch["name"])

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
        with control_read_session() as conn:
            row = (
                orm_session(conn)
                .execute(
                    select(CompanyMembershipModel, UserModel)
                    .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
                    .where(
                        CompanyMembershipModel.company_id == ctx.company_id,
                        CompanyMembershipModel.user_id == user_id,
                    )
                )
                .first()
            )
        if row is None:
            raise NotFoundError(f"Team member '{user_id}' not found in company '{ctx.slug}'")
        membership, user = row
        bid = membership.branch_id
        branch_name: str | None = None
        if bid is not None:
            branch = get_branch_by_id(ctx, bid)
            branch_name = str(branch["name"]) if branch is not None else None
        return self._serialize_member(
            user_id=membership.user_id,
            email=str(user.email),
            full_name=str(user.full_name),
            role=str(membership.role),
            branch_id=bid,
            branch_name=branch_name,
        )

    def list_team(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with control_read_session() as conn:
            rows = (
                orm_session(conn)
                .execute(
                    select(CompanyMembershipModel, UserModel)
                    .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
                    .where(CompanyMembershipModel.company_id == ctx.company_id)
                    .order_by(CompanyMembershipModel.created_at.asc(), UserModel.email.asc())
                )
                .all()
            )

        branch_ids = [m.branch_id for m, _u in rows if m.branch_id is not None]
        branch_map = get_branches_by_ids(ctx, branch_ids) if branch_ids else {}

        return [
            self._serialize_member(
                user_id=m.user_id,
                email=str(u.email),
                full_name=str(u.full_name),
                role=str(m.role),
                branch_id=m.branch_id,
                branch_name=(
                    str(branch_map[m.branch_id]["name"])
                    if m.branch_id is not None and m.branch_id in branch_map
                    else None
                ),
            )
            for m, u in rows
        ]

    def list_team_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        role: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        stmt = (
            select(CompanyMembershipModel, UserModel)
            .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
            .where(CompanyMembershipModel.company_id == ctx.company_id)
        )
        count_stmt = (
            select(func.count())
            .select_from(CompanyMembershipModel)
            .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
            .where(CompanyMembershipModel.company_id == ctx.company_id)
        )

        clean_role = role.strip() if role else ""
        if clean_role:
            stmt = stmt.where(CompanyMembershipModel.role == clean_role)
            count_stmt = count_stmt.where(CompanyMembershipModel.role == clean_role)

        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            q_cond = or_(UserModel.email.ilike(pattern), UserModel.full_name.ilike(pattern))
            stmt = stmt.where(q_cond)
            count_stmt = count_stmt.where(q_cond)

        offset = (page - 1) * page_size
        with control_read_session() as conn:
            db = orm_session(conn)
            total_count = int(db.scalar(count_stmt) or 0)
            rows = db.execute(
                stmt.order_by(CompanyMembershipModel.created_at.asc(), UserModel.email.asc())
                .limit(page_size)
                .offset(offset)
            ).all()

        branch_ids = [m.branch_id for m, _u in rows if m.branch_id is not None]
        branch_map = get_branches_by_ids(ctx, branch_ids) if branch_ids else {}

        members = [
            self._serialize_member(
                user_id=m.user_id,
                email=str(u.email),
                full_name=str(u.full_name),
                role=str(m.role),
                branch_id=m.branch_id,
                branch_name=(
                    str(branch_map[m.branch_id]["name"])
                    if m.branch_id is not None and m.branch_id in branch_map
                    else None
                ),
            )
            for m, u in rows
        ]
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
                db = orm_session(conn)
                existing = db.scalar(
                    select(UserModel).where(func.lower(UserModel.email) == normalized_email)
                )
                if existing is not None:
                    if bool(existing.is_platform_admin):
                        raise ConflictError(
                            "Platform administrator accounts cannot be added to tenant workspaces"
                        )
                    user_id = existing.id
                    member_company_ids = set(
                        db.scalars(
                            select(CompanyMembershipModel.company_id).where(
                                CompanyMembershipModel.user_id == user_id
                            )
                        ).all()
                    )
                    if ctx.company_id in member_company_ids:
                        raise ConflictError("User is already a member of this company")
                    if member_company_ids:
                        raise ConflictError("Email is already registered to an existing account")
                    stored_email = str(existing.email)
                    stored_name = str(existing.full_name)
                else:
                    user_id = uuid4()
                    stored_email = normalized_email
                    stored_name = clean_name
                    db.execute(
                        insert(UserModel).values(
                            id=user_id,
                            email=stored_email,
                            full_name=stored_name,
                            password_hash=hash_password(password),
                            is_platform_admin=False,
                        )
                    )

                db.execute(
                    insert(CompanyMembershipModel).values(
                        id=uuid4(),
                        user_id=user_id,
                        company_id=ctx.company_id,
                        role=parsed_role.value,
                        branch_id=branch_uuid,
                    )
                )
        except IntegrityError as exc:
            raise ConflictError("User is already a member of this company") from exc

        cache_service.delete("principal", str(user_id))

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
    ) -> None:
        member_branch_uuid = UUID(str(member["branch_id"])) if member["branch_id"] else None
        with company_session(ctx) as conn:
            record_audit_event(
                ctx,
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
            enqueue_outbox_event(
                ctx,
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
            db = orm_session(conn)
            row = db.execute(
                select(CompanyMembershipModel, UserModel)
                .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
                .where(
                    CompanyMembershipModel.company_id == ctx.company_id,
                    CompanyMembershipModel.user_id == target_user_id,
                )
            ).first()
            if row is None:
                raise NotFoundError(
                    f"Team member '{target_user_id}' not found in company '{ctx.slug}'"
                )
            membership, user = row
            if (
                bool(membership.is_temp_maintenance)
                or str(membership.role) == Role.MAINTENANCE_TECH.value
            ):
                raise ValidationError(
                    "Temporary maintenance accounts must be managed via Trace & Maintain"
                )

            new_role = parsed_role.value if parsed_role is not None else str(membership.role)
            if clear_branch_scope:
                new_branch_id: UUID | None = None
            elif validated_branch_id is not None:
                new_branch_id = validated_branch_id
            else:
                new_branch_id = membership.branch_id

            db.execute(
                update(CompanyMembershipModel)
                .where(
                    CompanyMembershipModel.company_id == ctx.company_id,
                    CompanyMembershipModel.user_id == target_user_id,
                )
                .values(role=new_role, branch_id=new_branch_id)
            )

        cache_service.delete("principal", str(target_user_id))

        branch_name: str | None = None
        if new_branch_id is not None:
            if validated_branch_name is not None:
                branch_name = validated_branch_name
            else:
                branch = get_branch_by_id(ctx, new_branch_id)
                branch_name = str(branch["name"]) if branch is not None else None

        return self._serialize_member(
            user_id=membership.user_id,
            email=str(user.email),
            full_name=str(user.full_name),
            role=new_role,
            branch_id=new_branch_id,
            branch_name=branch_name,
        )

    def remove_member(self, ctx: CompanyContext, actor_user_id: UUID, target_user_id: UUID) -> None:
        if target_user_id == actor_user_id:
            raise ValidationError("Cannot revoke your own company membership")

        with control_session() as conn:
            db = orm_session(conn)
            existing = db.scalar(
                select(CompanyMembershipModel).where(
                    CompanyMembershipModel.company_id == ctx.company_id,
                    CompanyMembershipModel.user_id == target_user_id,
                )
            )
            if existing is None:
                raise NotFoundError(
                    f"Team member '{target_user_id}' not found in company '{ctx.slug}'"
                )
            if (
                bool(existing.is_temp_maintenance)
                or str(existing.role) == Role.MAINTENANCE_TECH.value
            ):
                raise ValidationError(
                    "Temporary maintenance accounts must be managed via Trace & Maintain"
                )
            db.execute(
                delete(CompanyMembershipModel).where(
                    CompanyMembershipModel.company_id == ctx.company_id,
                    CompanyMembershipModel.user_id == target_user_id,
                )
            )
        cache_service.delete("principal", str(target_user_id))

    def get_user_by_id(
        self,
        user_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            user = orm_session(active_conn).scalar(select(UserModel).where(UserModel.id == user_id))
            return _serialize_user_brief(user) if user is not None else None

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_users_by_ids(
        self,
        user_ids: Sequence[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]:
        sa_conn = narrow_connection(conn)
        unique_ids = list(dict.fromkeys(user_ids))
        if not unique_ids:
            return {}

        def _query(active_conn: Connection) -> dict[UUID, dict[str, Any]]:
            users = (
                orm_session(active_conn)
                .scalars(select(UserModel).where(UserModel.id.in_(unique_ids)))
                .all()
            )
            return {u.id: _serialize_user_brief(u) for u in users}

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_user_by_email(
        self,
        email: str,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)
        norm_email = email.strip().lower()

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            user = orm_session(active_conn).scalar(
                select(UserModel).where(func.lower(UserModel.email) == norm_email)
            )
            return _serialize_user_brief(user) if user is not None else None

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def list_company_members_brief(
        self,
        company_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .execute(
                    select(CompanyMembershipModel, UserModel)
                    .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
                    .where(CompanyMembershipModel.company_id == company_id)
                    .order_by(CompanyMembershipModel.created_at.asc(), UserModel.email.asc())
                )
                .all()
            )
            return [
                {
                    "user_id": str(m.user_id),
                    "email": str(u.email),
                    "full_name": str(u.full_name),
                    "role": str(m.role),
                    "branch_id": str(m.branch_id) if m.branch_id else None,
                    "is_temp_maintenance": bool(m.is_temp_maintenance),
                }
                for m, u in rows
            ]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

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
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)
        norm_email = email.strip().lower()
        clean_name = full_name.strip()
        clean_notes = notes.strip()

        def _upsert(active_conn: Connection) -> dict[str, Any]:
            db = orm_session(active_conn)
            existing_user = db.scalar(
                select(UserModel).where(func.lower(UserModel.email) == norm_email)
            )

            if existing_user is not None:
                if bool(existing_user.is_platform_admin):
                    raise ConflictError(
                        "Platform administrator accounts cannot be used for tenant maintenance"
                    )
                user_id = existing_user.id
                other_memberships = db.scalars(
                    select(CompanyMembershipModel).where(CompanyMembershipModel.user_id == user_id)
                ).all()
                for m in other_memberships:
                    if m.company_id != company_id:
                        raise ConflictError("Email is already registered to another tenant account")
                    if (
                        not bool(m.is_temp_maintenance)
                        and str(m.role) != Role.MAINTENANCE_TECH.value
                    ):
                        raise ConflictError(
                            "Email already belongs to a permanent team member in this company"
                        )
                db.execute(
                    update(UserModel)
                    .where(UserModel.id == user_id)
                    .values(full_name=clean_name, password_hash=password_hash)
                )
                user = db.scalars(select(UserModel).where(UserModel.id == user_id)).one()
            else:
                user_id = uuid4()
                user = db.scalars(
                    insert(UserModel)
                    .values(
                        id=user_id,
                        email=norm_email,
                        full_name=clean_name,
                        password_hash=password_hash,
                        is_platform_admin=False,
                    )
                    .returning(UserModel)
                ).one()

            membership = db.scalar(
                pg_insert(CompanyMembershipModel)
                .values(
                    id=uuid4(),
                    user_id=user_id,
                    company_id=company_id,
                    role=Role.MAINTENANCE_TECH.value,
                    branch_id=None,
                    is_temp_maintenance=True,
                    expires_at=expires_at,
                    revoked_at=None,
                    notes=clean_notes,
                )
                .on_conflict_do_update(
                    index_elements=[
                        CompanyMembershipModel.user_id,
                        CompanyMembershipModel.company_id,
                    ],
                    set_={
                        "role": Role.MAINTENANCE_TECH.value,
                        "branch_id": None,
                        "is_temp_maintenance": True,
                        "expires_at": expires_at,
                        "revoked_at": None,
                        "notes": clean_notes,
                    },
                    where=or_(
                        CompanyMembershipModel.is_temp_maintenance.is_(True),
                        CompanyMembershipModel.role == Role.MAINTENANCE_TECH.value,
                    ),
                )
                .returning(CompanyMembershipModel)
            )
            if membership is None:
                raise ConflictError(
                    "Email already belongs to a permanent team member in this company"
                )
            db_now: datetime = active_conn.execute(select(func.now())).scalar_one()
            return _serialize_temp_membership(membership, user, db_now)

        if sa_conn is not None:
            result = _upsert(sa_conn)
            invalidate_after_commit(sa_conn, delete=("principal", str(result["user_id"])))
            return result
        with control_session() as session_conn:
            result = _upsert(session_conn)
        cache_service.delete("principal", str(result["user_id"]))
        return result

    def revoke_temp_maintenance_membership(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)

        def _revoke(active_conn: Connection) -> dict[str, Any] | None:
            db = orm_session(active_conn)
            updated = db.scalar(
                update(CompanyMembershipModel)
                .where(
                    CompanyMembershipModel.company_id == company_id,
                    CompanyMembershipModel.user_id == user_id,
                    or_(
                        CompanyMembershipModel.role == Role.MAINTENANCE_TECH.value,
                        CompanyMembershipModel.is_temp_maintenance.is_(True),
                    ),
                )
                .values(revoked_at=func.now())
                .returning(CompanyMembershipModel)
            )
            if updated is None:
                return None
            user = db.scalars(select(UserModel).where(UserModel.id == user_id)).one()
            db_now: datetime = active_conn.execute(select(func.now())).scalar_one()
            return _serialize_temp_membership(updated, user, db_now)

        if sa_conn is not None:
            result = _revoke(sa_conn)
            invalidate_after_commit(sa_conn, delete=("principal", str(user_id)))
            return result
        with control_session() as session_conn:
            result = _revoke(session_conn)
        cache_service.delete("principal", str(user_id))
        return result

    def list_temp_maintenance_memberships(
        self,
        company_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            db = orm_session(active_conn)
            db_now: datetime = active_conn.execute(select(func.now())).scalar_one()
            rows = db.execute(
                select(CompanyMembershipModel, UserModel)
                .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
                .where(
                    CompanyMembershipModel.company_id == company_id,
                    or_(
                        CompanyMembershipModel.role == Role.MAINTENANCE_TECH.value,
                        CompanyMembershipModel.is_temp_maintenance.is_(True),
                    ),
                )
                .order_by(CompanyMembershipModel.created_at.desc(), UserModel.email.asc())
            ).all()
            return [_serialize_temp_membership(m, u, db_now) for m, u in rows]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def list_active_company_members(
        self,
        company_id: UUID,
        *,
        exclude_temp_maintenance: bool = False,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            db = orm_session(active_conn)
            stmt = (
                select(CompanyMembershipModel, UserModel)
                .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
                .where(
                    CompanyMembershipModel.company_id == company_id,
                    UserModel.is_platform_admin.is_(False),
                    CompanyMembershipModel.revoked_at.is_(None),
                    or_(
                        CompanyMembershipModel.expires_at.is_(None),
                        CompanyMembershipModel.expires_at > func.now(),
                    ),
                )
            )
            if exclude_temp_maintenance:
                stmt = stmt.where(
                    CompanyMembershipModel.is_temp_maintenance.is_(False),
                    CompanyMembershipModel.role != Role.MAINTENANCE_TECH.value,
                )
            rows = db.execute(stmt.order_by(UserModel.full_name.asc(), UserModel.email.asc())).all()
            return [
                {
                    "user_id": str(u.id),
                    "email": str(u.email),
                    "full_name": str(u.full_name),
                    "role": str(m.role),
                    "is_temp_maintenance": bool(m.is_temp_maintenance),
                }
                for m, u in rows
            ]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_active_company_member(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        exclude_temp_maintenance: bool = False,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            db = orm_session(active_conn)
            stmt = (
                select(CompanyMembershipModel, UserModel)
                .join(UserModel, UserModel.id == CompanyMembershipModel.user_id)
                .where(
                    CompanyMembershipModel.company_id == company_id,
                    CompanyMembershipModel.user_id == user_id,
                    UserModel.is_platform_admin.is_(False),
                    CompanyMembershipModel.revoked_at.is_(None),
                    or_(
                        CompanyMembershipModel.expires_at.is_(None),
                        CompanyMembershipModel.expires_at > func.now(),
                    ),
                )
            )
            if exclude_temp_maintenance:
                stmt = stmt.where(
                    CompanyMembershipModel.is_temp_maintenance.is_(False),
                    CompanyMembershipModel.role != Role.MAINTENANCE_TECH.value,
                )
            row = db.execute(stmt).first()
            if row is None:
                return None
            m, u = row
            return {
                "user_id": str(u.id),
                "email": str(u.email),
                "full_name": str(u.full_name),
                "role": str(m.role),
                "is_temp_maintenance": bool(m.is_temp_maintenance),
            }

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def update_temp_maintenance_expiry(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        expires_at: datetime,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)

        def _update(active_conn: Connection) -> dict[str, Any] | None:
            db = orm_session(active_conn)
            updated = db.scalar(
                update(CompanyMembershipModel)
                .where(
                    CompanyMembershipModel.company_id == company_id,
                    CompanyMembershipModel.user_id == user_id,
                    or_(
                        CompanyMembershipModel.role == Role.MAINTENANCE_TECH.value,
                        CompanyMembershipModel.is_temp_maintenance.is_(True),
                    ),
                )
                .values(expires_at=expires_at, revoked_at=None)
                .returning(CompanyMembershipModel)
            )
            if updated is None:
                return None
            user = db.scalars(select(UserModel).where(UserModel.id == user_id)).one()
            db_now: datetime = active_conn.execute(select(func.now())).scalar_one()
            return _serialize_temp_membership(updated, user, db_now)

        if sa_conn is not None:
            result = _update(sa_conn)
            invalidate_after_commit(sa_conn, delete=("principal", str(user_id)))
            return result
        with control_session() as session_conn:
            result = _update(session_conn)
        cache_service.delete("principal", str(user_id))
        return result

    def get_company_membership(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            db = orm_session(active_conn)
            membership = db.scalar(
                select(CompanyMembershipModel).where(
                    CompanyMembershipModel.company_id == company_id,
                    CompanyMembershipModel.user_id == user_id,
                )
            )
            if membership is None:
                return None
            db_now: datetime = active_conn.execute(select(func.now())).scalar_one()
            is_revoked = membership.revoked_at is not None
            is_expired = membership.expires_at is not None and membership.expires_at <= db_now
            return {
                "user_id": str(membership.user_id),
                "company_id": str(membership.company_id),
                "role": str(membership.role),
                "is_temp_maintenance": bool(membership.is_temp_maintenance),
                "expires_at": membership.expires_at.isoformat() if membership.expires_at else None,
                "revoked_at": membership.revoked_at.isoformat() if membership.revoked_at else None,
                "is_revoked": is_revoked,
                "is_expired": is_expired,
                "is_inactive": is_revoked or is_expired,
            }

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def list_platform_admins(
        self,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            users = (
                orm_session(active_conn)
                .scalars(
                    select(UserModel)
                    .where(UserModel.is_platform_admin.is_(True))
                    .order_by(UserModel.full_name.asc(), UserModel.email.asc())
                )
                .all()
            )
            return [_serialize_user_brief(u) for u in users]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)
