from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class LookupRecordCreateRequest(BaseModel):
    record_code: str = Field(..., min_length=3, max_length=64)
    category: str = Field(..., min_length=2, max_length=64)
    subject_name: str = Field(..., min_length=2, max_length=160)
    status_badge: str = "verified"
    summary: str = ""
    description: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    query_fee_cents: int = Field(default=250, ge=0)


class LookupRecordUpdateRequest(BaseModel):
    category: str | None = None
    subject_name: str | None = None
    status_badge: str | None = None
    summary: str | None = None
    description: str | None = None
    details: dict[str, Any] | None = None
    translations: dict[str, dict[str, str]] | None = None
    query_fee_cents: int | None = Field(default=None, ge=0)
    version_lock: int | None = Field(default=None, ge=1)


class LookupOrderCreateRequest(BaseModel):
    record_code: str
    requester_email: str = Field(..., min_length=4, max_length=160)
