from __future__ import annotations

from pydantic import BaseModel, Field


class BranchCreateRequest(BaseModel):
    code: str = Field(..., min_length=2, max_length=24)
    name: str = Field(..., min_length=2, max_length=120)
    city: str = ""
    address: str = ""
    description: str = ""
    manager_name: str = ""
    is_headquarters: bool = False
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)


class BranchUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    city: str | None = Field(default=None, max_length=80)
    address: str | None = None
    description: str | None = None
    manager_name: str | None = Field(default=None, max_length=120)
    is_active: bool | None = None
    translations: dict[str, dict[str, str]] | None = None
    version_lock: int | None = Field(default=None, ge=1)
