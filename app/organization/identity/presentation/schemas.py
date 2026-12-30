from __future__ import annotations

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    email: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=8, max_length=128)


class TeamInviteRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=160)
    full_name: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)
    role: str
    branch_id: str | None = None


class TeamUpdateRequest(BaseModel):
    role: str | None = None
    branch_id: str | None = None
    clear_branch_scope: bool = False
