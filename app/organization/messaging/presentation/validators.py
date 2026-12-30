from __future__ import annotations

import re
from uuid import UUID

from app.shared_kernel.domain.constants import (
    TRACEABLE_MODULES,
    Role,
    SupportTicketCategory,
    SupportTicketPriority,
    SupportTicketStatus,
)
from app.shared_kernel.domain.exceptions import (
    AuthorizationError,
    ForbiddenRoleError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal

_ROOM_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")
_VALID_CATEGORIES = frozenset(c.value for c in SupportTicketCategory)
_VALID_PRIORITIES = frozenset(p.value for p in SupportTicketPriority)
_VALID_STATUSES = frozenset(s.value for s in SupportTicketStatus)
_VALID_MODULES = frozenset({"general", *TRACEABLE_MODULES})


def build_dm_room_key(user_a: UUID, user_b: UUID) -> str:
    sa, sb = str(user_a), str(user_b)
    low, high = (sa, sb) if sa <= sb else (sb, sa)
    return f"dm:{low}:{high}"


def _parse_dm_room_key(room_key: str, caller_user_id: UUID) -> tuple[UUID, UUID]:
    parts = room_key.split(":")
    if len(parts) != 3 or parts[0] != "dm":
        raise ValidationError("Invalid direct message room_key format")
    try:
        u1 = UUID(parts[1])
        u2 = UUID(parts[2])
    except ValueError as exc:
        raise ValidationError("Direct message room_key must contain valid UUIDs") from exc
    if caller_user_id not in {u1, u2}:
        raise AuthorizationError("Forbidden: you are not a participant in this direct message room")
    if u1 == u2:
        raise ValidationError("Cannot open a direct message room with yourself")
    return u1, u2


def resolve_tenant_read_room_key(
    caller_user_id: UUID,
    *,
    peer_user_id: UUID | None,
    room_key: str | None,
) -> str:
    if peer_user_id is not None:
        if peer_user_id == caller_user_id:
            raise ValidationError("peer_user_id cannot be your own user ID")
        return build_dm_room_key(caller_user_id, peer_user_id)
    if room_key and room_key.strip():
        clean = room_key.strip()
        if clean.startswith("dm:"):
            u1, u2 = _parse_dm_room_key(clean, caller_user_id)
            return build_dm_room_key(u1, u2)
        lowered = clean.lower()
        if not _ROOM_KEY_RE.match(lowered):
            raise ValidationError("Invalid room_key format")
        return lowered
    return "general"


def resolve_tenant_write_room_and_recipient(
    caller_user_id: UUID,
    *,
    recipient_user_id: UUID | None,
    room_key: str | None,
) -> tuple[str, UUID | None]:
    if recipient_user_id is not None:
        if recipient_user_id == caller_user_id:
            raise ValidationError("Cannot send a direct message to yourself")
        return build_dm_room_key(caller_user_id, recipient_user_id), recipient_user_id
    if room_key and room_key.strip():
        clean = room_key.strip()
        if clean.startswith("dm:"):
            u1, u2 = _parse_dm_room_key(clean, caller_user_id)
            peer = u2 if u1 == caller_user_id else u1
            return build_dm_room_key(u1, u2), peer
        lowered = clean.lower()
        if not _ROOM_KEY_RE.match(lowered):
            raise ValidationError("Invalid room_key format")
        return lowered, None
    return "general", None


def validate_message_body(body: str) -> str:
    clean = body.strip()
    if not clean:
        raise ValidationError("Message body cannot be empty")
    if len(clean) > 4000:
        raise ValidationError("Message body exceeds maximum length of 4000 characters")
    return clean


def validate_support_ticket_create(
    subject: str,
    description: str,
    category: str,
    priority: str,
    module_code: str,
) -> tuple[str, str, str, str, str]:
    clean_subject = subject.strip()
    if len(clean_subject) < 3 or len(clean_subject) > 200:
        raise ValidationError("Ticket subject must be between 3 and 200 characters")
    clean_desc = description.strip()
    if len(clean_desc) > 5000:
        raise ValidationError("Ticket description exceeds maximum length of 5000 characters")
    clean_cat = category.strip().lower()
    if clean_cat not in _VALID_CATEGORIES:
        raise ValidationError(
            f"Unsupported category '{category}'. Allowed: {', '.join(sorted(_VALID_CATEGORIES))}"
        )
    clean_pri = priority.strip().lower()
    if clean_pri not in _VALID_PRIORITIES:
        raise ValidationError(
            f"Unsupported priority '{priority}'. Allowed: {', '.join(sorted(_VALID_PRIORITIES))}"
        )
    clean_mod = module_code.strip().lower()
    if clean_mod not in _VALID_MODULES:
        raise ValidationError(
            f"Unsupported module_code '{module_code}'. Allowed: {', '.join(sorted(_VALID_MODULES))}"
        )
    return clean_subject, clean_desc, clean_cat, clean_pri, clean_mod


def validate_ticket_filters(
    status: str | None,
    priority: str | None,
) -> tuple[str | None, str | None]:
    norm_status: str | None = None
    if status and status.strip():
        norm_status = status.strip().lower()
        if norm_status not in _VALID_STATUSES:
            raise ValidationError(
                f"Unsupported status '{status}'. Allowed: {', '.join(sorted(_VALID_STATUSES))}"
            )
    norm_priority: str | None = None
    if priority and priority.strip():
        norm_priority = priority.strip().lower()
        if norm_priority not in _VALID_PRIORITIES:
            allowed = ", ".join(sorted(_VALID_PRIORITIES))
            raise ValidationError(f"Unsupported priority '{priority}'. Allowed: {allowed}")
    return norm_status, norm_priority


def require_non_maintenance_tenant_staff(principal: AuthPrincipal, company_slug: str) -> None:
    claim = principal.memberships.get(company_slug)
    if claim is None or claim.role == Role.MAINTENANCE_TECH or claim.is_temp_maintenance:
        raise ForbiddenRoleError(
            "Forbidden: temporary maintenance technicians cannot access Platform Support Tickets"
        )
