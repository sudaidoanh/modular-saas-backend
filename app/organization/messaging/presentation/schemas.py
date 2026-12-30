from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field

from app.shared_kernel.domain.constants import SupportTicketCategory, SupportTicketPriority


class TenantMessageCreateRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)
    recipient_user_id: UUID | None = None
    room_key: str | None = Field(default=None, max_length=80)


class TenantSupportTicketCreateRequest(BaseModel):
    subject: str = Field(..., min_length=3, max_length=200)
    description: str = Field(default="", max_length=5000)
    category: str = Field(default=SupportTicketCategory.INVESTIGATION.value, max_length=32)
    priority: str = Field(default=SupportTicketPriority.MEDIUM.value, max_length=24)
    module_code: str = Field(default="general", max_length=32)


class TenantSupportTicketMessageCreateRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)
