from __future__ import annotations

import re
from datetime import date

from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import ValidationError

KANBAN_TASK_STATUSES: tuple[str, ...] = (
    "backlog",
    "todo",
    "in_progress",
    "in_review",
    "done",
    "blocked",
)
KANBAN_TASK_PRIORITIES: tuple[str, ...] = ("low", "medium", "high", "urgent")

_VALID_STATUSES: frozenset[str] = frozenset(KANBAN_TASK_STATUSES)
_VALID_PRIORITIES: frozenset[str] = frozenset(KANBAN_TASK_PRIORITIES)
_DUE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

MAX_KANBAN_TAGS = 10
MAX_KANBAN_TAG_LENGTH = 32
MAX_KANBAN_TITLE_LENGTH = 200
MAX_KANBAN_DESCRIPTION_LENGTH = 10000
MAX_KANBAN_COMMENT_LENGTH = 4000


def validate_kanban_title(title: str) -> str:
    clean = title.strip()
    if not clean:
        raise ValidationError("Task title cannot be empty")
    if len(clean) > MAX_KANBAN_TITLE_LENGTH:
        raise ValidationError(
            f"Task title exceeds maximum length of {MAX_KANBAN_TITLE_LENGTH} characters"
        )
    return clean


def validate_kanban_description(description: str) -> str:
    clean = description.strip()
    if len(clean) > MAX_KANBAN_DESCRIPTION_LENGTH:
        raise ValidationError(
            f"Task description exceeds maximum length of {MAX_KANBAN_DESCRIPTION_LENGTH} characters"
        )
    return clean


def validate_kanban_status(status: str) -> str:
    clean = status.strip().lower()
    if clean not in _VALID_STATUSES:
        allowed = ", ".join(KANBAN_TASK_STATUSES)
        raise ValidationError(f"Unsupported status '{status}'. Allowed: {allowed}")
    return clean


def validate_kanban_priority(priority: str) -> str:
    clean = priority.strip().lower()
    if clean not in _VALID_PRIORITIES:
        allowed = ", ".join(KANBAN_TASK_PRIORITIES)
        raise ValidationError(f"Unsupported priority '{priority}'. Allowed: {allowed}")
    return clean


def validate_kanban_due_date(due_date: str | None) -> str | None:
    if due_date is None:
        return None
    clean = due_date.strip()
    if not clean:
        return None
    if not _DUE_DATE_RE.match(clean):
        raise ValidationError(f"Invalid due_date '{due_date}': expected YYYY-MM-DD")
    try:
        date.fromisoformat(clean)
    except ValueError as exc:
        raise ValidationError(f"Invalid due_date '{due_date}': not a valid calendar date") from exc
    return clean


def validate_kanban_tags(tags: list[str]) -> list[str]:
    if len(tags) > MAX_KANBAN_TAGS:
        raise ValidationError(f"A task may have at most {MAX_KANBAN_TAGS} tags")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        clean = raw.strip()
        if not clean:
            raise ValidationError("Task tags cannot be empty")
        if len(clean) > MAX_KANBAN_TAG_LENGTH:
            raise ValidationError(
                f"Tag '{clean}' exceeds maximum length of {MAX_KANBAN_TAG_LENGTH} characters"
            )
        if clean not in seen:
            seen.add(clean)
            normalized.append(clean)
    return normalized


def validate_kanban_position(position: int) -> int:
    if position < 0:
        raise ValidationError("Task position must be >= 0")
    return int(position)


def validate_kanban_comment_body(body: str) -> str:
    clean = body.strip()
    if not clean:
        raise ValidationError("Comment body cannot be empty")
    if len(clean) > MAX_KANBAN_COMMENT_LENGTH:
        raise ValidationError(
            f"Comment body exceeds maximum length of {MAX_KANBAN_COMMENT_LENGTH} characters"
        )
    return clean


def can_delete_kanban_task(role: Role | None, actor_email: str, created_by_email: str) -> bool:
    if role is None or role == Role.MAINTENANCE_TECH:
        return False
    if role in {Role.COMPANY_OWNER, Role.BRANCH_MANAGER}:
        return True
    return actor_email.strip().lower() == created_by_email.strip().lower()
