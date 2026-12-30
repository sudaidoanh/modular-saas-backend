from __future__ import annotations

from uuid import UUID

from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import ValidationError


def validate_company_role(role: str) -> Role:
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


def validate_team_invite_input(
    email: str,
    full_name: str,
    role: str,
    branch_id: str | None,
) -> None:
    normalized_email = email.strip().lower()
    if "@" not in normalized_email:
        raise ValidationError("A valid email address is required")
    if not full_name.strip():
        raise ValidationError("Full name is required")
    validate_company_role(role)
    if branch_id is not None:
        try:
            UUID(branch_id)
        except ValueError as exc:
            raise ValidationError(f"Invalid branch_id '{branch_id}'") from exc


def validate_team_update_input(
    actor_user_id: UUID,
    target_user_id: UUID,
    role: str | None,
    branch_id: str | None,
    clear_branch_scope: bool,
) -> None:
    if target_user_id == actor_user_id and role is not None and role != Role.COMPANY_OWNER.value:
        raise ValidationError("Company owner cannot demote themselves")
    if clear_branch_scope and branch_id is not None:
        raise ValidationError("Cannot provide both branch_id and clear_branch_scope=true")
    if role is not None:
        validate_company_role(role)
    if branch_id is not None:
        try:
            UUID(branch_id)
        except ValueError as exc:
            raise ValidationError(f"Invalid branch_id '{branch_id}'") from exc


def validate_not_self_revoke(actor_user_id: UUID, target_user_id: UUID) -> None:
    if target_user_id == actor_user_id:
        raise ValidationError("Cannot revoke your own company membership")
