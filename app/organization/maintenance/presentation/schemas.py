from __future__ import annotations

from pydantic import BaseModel, Field

from app.shared_kernel.domain.constants import DEFAULT_TECH_TTL_DAYS, MAX_TECH_TTL_DAYS


class TechnicianCreateRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=160)
    full_name: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)
    ttl_days: int = Field(default=DEFAULT_TECH_TTL_DAYS, ge=1, le=MAX_TECH_TTL_DAYS)
    notes: str = Field(default="", max_length=500)


class TechnicianExpiryUpdateRequest(BaseModel):
    ttl_days: int = Field(..., ge=1, le=MAX_TECH_TTL_DAYS)


class AccessRequestCreateRequest(BaseModel):
    module_code: str = Field(..., min_length=2, max_length=32)
    reason: str = Field(default="", max_length=1000)
    requested_duration_hours: int = Field(default=24, ge=1, le=MAX_TECH_TTL_DAYS * 24)


class AccessRequestApproveRequest(BaseModel):
    duration_hours: int | None = Field(default=None, ge=1, le=MAX_TECH_TTL_DAYS * 24)
    review_note: str = Field(default="", max_length=500)


class AccessRequestReviewNoteRequest(BaseModel):
    review_note: str = Field(default="", max_length=500)
