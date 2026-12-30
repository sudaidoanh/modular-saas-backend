from __future__ import annotations

from uuid import UUID

from sqlalchemy import text

from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.value_objects import AuthPrincipal, MembershipClaim
from app.shared_kernel.infrastructure.db.session import control_session


class SqlAlchemyPrincipalRepository:
    def load_principal(self, user_id: UUID) -> AuthPrincipal | None:
        with control_session() as conn:
            user = (
                conn.execute(
                    text(
                        "SELECT id, email, full_name, is_platform_admin "
                        "FROM public.users WHERE id = :uid"
                    ),
                    {"uid": user_id},
                )
                .mappings()
                .first()
            )
            if not user:
                return None

            is_platform_admin = bool(user["is_platform_admin"])
            if is_platform_admin:
                memberships: dict[str, MembershipClaim] = {}
            else:
                rows = (
                    conn.execute(
                        text(
                            "SELECT c.slug, m.role, m.branch_id, m.is_temp_maintenance, "
                            "m.expires_at, m.revoked_at "
                            "FROM public.company_memberships m "
                            "JOIN public.companies c ON c.id = m.company_id "
                            "WHERE m.user_id = :uid "
                            "AND m.revoked_at IS NULL "
                            "AND (m.expires_at IS NULL OR m.expires_at > NOW())"
                        ),
                        {"uid": user_id},
                    )
                    .mappings()
                    .all()
                )
                memberships = {
                    str(r["slug"]): MembershipClaim(
                        role=Role(str(r["role"])),
                        branch_id=str(r["branch_id"]) if r["branch_id"] else None,
                        is_temp_maintenance=bool(r["is_temp_maintenance"]),
                        expires_at=r["expires_at"].isoformat() if r["expires_at"] else None,
                    )
                    for r in rows
                }

        return AuthPrincipal(
            user_id=UUID(str(user["id"])),
            email=str(user["email"]),
            full_name=str(user["full_name"]),
            is_platform_admin=is_platform_admin,
            memberships=memberships,
        )
