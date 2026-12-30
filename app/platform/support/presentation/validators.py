from __future__ import annotations

import re
from uuid import UUID

from app.shared_kernel.domain.constants import SupportTicketPriority, SupportTicketStatus
from app.shared_kernel.domain.exceptions import AuthorizationError, ValidationError

_ROOM_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")
_VALID_STATUSES = frozenset(s.value for s in SupportTicketStatus)
_VALID_PRIORITIES = frozenset(p.value for p in SupportTicketPriority)


def build_platform_dm_room_key(user_a: UUID, user_b: UUID) -> str:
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


def resolve_platform_read_room_key(
    caller_user_id: UUID,
    *,
    peer_user_id: UUID | None,
    room_key: str | None,
) -> str:
    if peer_user_id is not None:
        if peer_user_id == caller_user_id:
            raise ValidationError("peer_user_id cannot be your own user ID")
        return build_platform_dm_room_key(caller_user_id, peer_user_id)
    if room_key and room_key.strip():
        clean = room_key.strip()
        if clean.startswith("dm:"):
            u1, u2 = _parse_dm_room_key(clean, caller_user_id)
            return build_platform_dm_room_key(u1, u2)
        lowered = clean.lower()
        if not _ROOM_KEY_RE.match(lowered):
            raise ValidationError("Invalid room_key format")
        return lowered
    return "ops-general"


def resolve_platform_write_room_and_recipient(
    caller_user_id: UUID,
    *,
    recipient_user_id: UUID | None,
    room_key: str | None,
) -> tuple[str, UUID | None]:
    if recipient_user_id is not None:
        if recipient_user_id == caller_user_id:
            raise ValidationError("Cannot send a direct message to yourself")
        return build_platform_dm_room_key(caller_user_id, recipient_user_id), recipient_user_id
    if room_key and room_key.strip():
        clean = room_key.strip()
        if clean.startswith("dm:"):
            u1, u2 = _parse_dm_room_key(clean, caller_user_id)
            peer = u2 if u1 == caller_user_id else u1
            return build_platform_dm_room_key(u1, u2), peer
        lowered = clean.lower()
        if not _ROOM_KEY_RE.match(lowered):
            raise ValidationError("Invalid room_key format")
        return lowered, None
    return "ops-general", None


def validate_platform_message_body(body: str) -> str:
    clean = body.strip()
    if not clean:
        raise ValidationError("Message body cannot be empty")
    if len(clean) > 4000:
        raise ValidationError("Message body exceeds maximum length of 4000 characters")
    return clean


def validate_platform_ticket_filters(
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


def validate_platform_ticket_update(
    status: str | None,
    priority: str | None,
    resolution_summary: str | None,
) -> tuple[str | None, str | None, str | None]:
    norm_status, norm_priority = validate_platform_ticket_filters(status, priority)
    norm_summary: str | None = None
    if resolution_summary is not None:
        norm_summary = resolution_summary.strip()
        if len(norm_summary) > 4000:
            raise ValidationError("resolution_summary exceeds maximum length of 4000 characters")
    return norm_status, norm_priority, norm_summary
