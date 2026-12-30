from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field


class PlatformMessageCreateRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)
    recipient_user_id: UUID | None = None
    room_key: str | None = Field(default=None, max_length=80)


class PlatformSupportTicketUpdateRequest(BaseModel):
    status: str | None = Field(default=None, max_length=32)
    priority: str | None = Field(default=None, max_length=24)
    assignee_user_id: UUID | None = None
    resolution_summary: str | None = Field(default=None, max_length=4000)
    version_lock: int | None = Field(default=None, ge=1)


class PlatformSupportTicketMessageCreateRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)
