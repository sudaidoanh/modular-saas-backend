from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.shared_kernel.domain.constants import Permission, Role
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    ConflictError,
    DomainError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext, MembershipClaim
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.security.jwt_service import (
    create_access_token,
    hash_password,
    verify_password,
)
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    get_current_principal,
    get_mail_adapter,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["identity"])


class LoginRequest(BaseModel):
    email: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=8, max_length=128)


class TeamInviteRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=160)
    full_name: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)
    role: str
    branch_id: str | None = None


class TeamUpdateRequest(BaseModel):
    role: str | None = None
    branch_id: str | None = None
    clear_branch_scope: bool = False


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


def _validate_company_role(role: str) -> Role:
    try:
        parsed = Role(role)
    except ValueError as exc:
        raise ValidationError(f"Unsupported company role '{role}'") from exc
    if parsed == Role.PLATFORM_ADMIN:
        raise ValidationError("Cannot assign platform_admin role via company team management")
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

        parsed_role = _validate_company_role(role)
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
                    if bool(existing["is_platform_admin"]) or member_company_ids:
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

        parsed_role = _validate_company_role(role) if role is not None else None
        validated_branch_id: UUID | None = None
        validated_branch_name: str | None = None
        if branch_id is not None:
            validated_branch_id, validated_branch_name = self._resolve_active_branch(ctx, branch_id)

        with control_session() as conn:
            existing = (
                conn.execute(
                    text(
                        "SELECT m.user_id, u.email, u.full_name, m.role, m.branch_id "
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
            result = conn.execute(
                text(
                    "DELETE FROM public.company_memberships "
                    "WHERE company_id = :cid AND user_id = :uid"
                ),
                {"cid": ctx.company_id, "uid": target_user_id},
            )
            if result.rowcount == 0:
                raise NotFoundError(
                    f"Team member '{target_user_id}' not found in company '{ctx.slug}'"
                )


def authenticate_user(email: str, password: str) -> dict[str, Any]:
    return SqlAlchemyIdentityRepository().authenticate(email, password)


@router.post("/api/auth/login")
def login(body: LoginRequest) -> dict[str, Any]:
    try:
        return authenticate_user(body.email, body.password)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/auth/me")
def me(principal: AuthPrincipal = Depends(get_current_principal)) -> dict[str, Any]:
    return _serialize_principal(principal)


@router.post("/api/auth/change-password")
def change_password(
    body: ChangePasswordRequest,
    principal: AuthPrincipal = Depends(get_current_principal),
) -> dict[str, str]:
    try:
        return SqlAlchemyIdentityRepository().change_password(
            principal.user_id, body.current_password, body.new_password
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/team")
def list_team(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> list[dict[str, Any]]:
    try:
        return SqlAlchemyIdentityRepository().list_team(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/team", status_code=201)
def invite_team_member(
    body: TeamInviteRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    try:
        member = SqlAlchemyIdentityRepository().invite_member(
            ctx,
            email=body.email,
            full_name=body.full_name,
            password=body.password,
            role=body.role,
            branch_id=body.branch_id,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)

    scope_text = f" for branch {member['branch_name']}" if member["branch_name"] else ""
    subject = f"Welcome to {ctx.name}"
    body_text = (
        f"Hello {member['full_name']},\n\n"
        f"You have been added to {ctx.name} ({ctx.slug}) as {member['role']}{scope_text}."
    )
    role = principal.role_for_company(ctx.slug)
    member_branch_uuid = UUID(str(member["branch_id"])) if member["branch_id"] else None
    with company_session(ctx) as conn:
        SqlAlchemyAuditRepository().record_event(
            ctx=ctx,
            actor_email=principal.email,
            actor_role=role.value if role else "",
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
        SqlAlchemyOutboxRepository().enqueue_event(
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

    mail.send_email(
        to_email=str(member["email"]),
        subject=subject,
        body_text=body_text,
    )
    return member


@router.patch("/api/admin/team/{user_id}")
def update_team_member(
    user_id: UUID,
    body: TeamUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> dict[str, Any]:
    try:
        member = SqlAlchemyIdentityRepository().update_member(
            ctx,
            principal.user_id,
            user_id,
            role=body.role,
            branch_id=body.branch_id,
            clear_branch_scope=body.clear_branch_scope,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    role = principal.role_for_company(ctx.slug)
    member_branch_uuid = UUID(str(member["branch_id"])) if member["branch_id"] else None
    SqlAlchemyAuditRepository().record_event(
        ctx=ctx,
        actor_email=principal.email,
        actor_role=role.value if role else "",
        action="team.update",
        resource_type="team_member",
        resource_id=str(user_id),
        metadata={
            "email": str(member["email"]),
            "role": str(member["role"]),
            "branch_id": member["branch_id"],
            "clear_branch_scope": body.clear_branch_scope,
        },
        branch_id=member_branch_uuid,
    )
    return member


@router.delete("/api/admin/team/{user_id}", status_code=204)
def remove_team_member(
    user_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> None:
    try:
        SqlAlchemyIdentityRepository().remove_member(ctx, principal.user_id, user_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    role = principal.role_for_company(ctx.slug)
    SqlAlchemyAuditRepository().record_event(
        ctx=ctx,
        actor_email=principal.email,
        actor_role=role.value if role else "",
        action="team.revoke",
        resource_type="team_member",
        resource_id=str(user_id),
        metadata={"target_user_id": str(user_id)},
        branch_id=None,
    )
