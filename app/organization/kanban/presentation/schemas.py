from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field


class KanbanTaskCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)
    status: str = Field(default="todo", max_length=32)
    priority: str = Field(default="medium", max_length=16)
    assignee_user_id: UUID | None = None
    branch_id: UUID | None = None
    due_date: str | None = Field(default=None, max_length=24)
    tags: list[str] = Field(default_factory=list)


class KanbanTaskUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    status: str | None = Field(default=None, max_length=32)
    priority: str | None = Field(default=None, max_length=16)
    assignee_user_id: UUID | None = None
    branch_id: UUID | None = None
    due_date: str | None = Field(default=None, max_length=24)
    tags: list[str] | None = None
    position: int | None = Field(default=None, ge=0)
    version_lock: int = Field(..., ge=1)


class KanbanTaskCommentCreateRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)
