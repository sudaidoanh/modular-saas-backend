from __future__ import annotations

from typing import Any
from uuid import UUID

from app.organization.kanban.domain.rules import (
    validate_kanban_comment_body,
    validate_kanban_description,
    validate_kanban_due_date,
    validate_kanban_position,
    validate_kanban_priority,
    validate_kanban_status,
    validate_kanban_tags,
    validate_kanban_title,
)
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import ForbiddenRoleError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal


def require_kanban_write_access(principal: AuthPrincipal, company_slug: str) -> None:
    claim = principal.memberships.get(company_slug)
    if claim is None or claim.role == Role.MAINTENANCE_TECH or claim.is_temp_maintenance:
        raise ForbiddenRoleError("Maintenance technician accounts are strictly read-only")


def parse_optional_uuid(raw: str | None, field_name: str) -> UUID | None:
    if raw is None or not raw.strip():
        return None
    try:
        return UUID(raw.strip())
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{raw}'") from exc


def validate_board_filters(
    priority: str | None,
    assignee_user_id: str | None,
    branch_id: str | None,
) -> tuple[str | None, UUID | None, UUID | None]:
    norm_priority = (
        validate_kanban_priority(priority) if priority is not None and priority.strip() else None
    )
    norm_assignee = parse_optional_uuid(assignee_user_id, "assignee_user_id")
    norm_branch = parse_optional_uuid(branch_id, "branch_id")
    return norm_priority, norm_assignee, norm_branch


def validate_task_create(
    *,
    title: str,
    description: str,
    status: str,
    priority: str,
    due_date: str | None,
    tags: list[str],
) -> tuple[str, str, str, str, str | None, list[str]]:
    return (
        validate_kanban_title(title),
        validate_kanban_description(description),
        validate_kanban_status(status),
        validate_kanban_priority(priority),
        validate_kanban_due_date(due_date),
        validate_kanban_tags(tags),
    )


def validate_task_update(
    *,
    fields_set: set[str],
    title: str | None,
    description: str | None,
    status: str | None,
    priority: str | None,
    assignee_user_id: UUID | None,
    branch_id: UUID | None,
    due_date: str | None,
    tags: list[str] | None,
    position: int | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "title": None,
        "description": None,
        "status": None,
        "priority": None,
        "assignee_provided": "assignee_user_id" in fields_set,
        "assignee_user_id": assignee_user_id,
        "branch_provided": "branch_id" in fields_set,
        "branch_id": branch_id,
        "due_date_provided": "due_date" in fields_set,
        "due_date": None,
        "tags": None,
        "position": None,
    }
    if "title" in fields_set:
        if title is None:
            raise ValidationError("Task title cannot be null")
        out["title"] = validate_kanban_title(title)
    if "description" in fields_set:
        if description is None:
            raise ValidationError("Task description cannot be null")
        out["description"] = validate_kanban_description(description)
    if "status" in fields_set:
        if status is None:
            raise ValidationError("Task status cannot be null")
        out["status"] = validate_kanban_status(status)
    if "priority" in fields_set:
        if priority is None:
            raise ValidationError("Task priority cannot be null")
        out["priority"] = validate_kanban_priority(priority)
    if "due_date" in fields_set:
        out["due_date"] = validate_kanban_due_date(due_date)
    if "tags" in fields_set:
        if tags is None:
            raise ValidationError("Task tags cannot be null")
        out["tags"] = validate_kanban_tags(tags)
    if "position" in fields_set:
        if position is None:
            raise ValidationError("Task position cannot be null")
        out["position"] = validate_kanban_position(position)
    return out


def validate_comment_body(body: str) -> str:
    return validate_kanban_comment_body(body)
