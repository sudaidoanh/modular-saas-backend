from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class TenantKanbanRepositoryPort(Protocol):
    def count_tasks(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...

    def list_assignees(self, ctx: CompanyContext) -> list[dict[str, Any]]: ...

    def get_active_member(
        self, ctx: CompanyContext, target_user_id: UUID
    ) -> dict[str, Any] | None: ...

    def get_board(
        self,
        ctx: CompanyContext,
        *,
        priority: str | None = None,
        assignee_user_id: UUID | None = None,
        branch_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]: ...

    def create_task(
        self,
        ctx: CompanyContext,
        *,
        actor_email: str,
        actor_role: str,
        title: str,
        description: str,
        status: str,
        priority: str,
        assignee_user_id: UUID | None,
        assignee_name: str,
        assignee_email: str,
        branch_id: UUID | None,
        due_date: str | None,
        tags: list[str],
    ) -> dict[str, Any]: ...

    def get_task(self, ctx: CompanyContext, task_id: UUID) -> dict[str, Any]: ...

    def get_task_detail(self, ctx: CompanyContext, task_id: UUID) -> dict[str, Any]: ...

    def update_task(
        self,
        ctx: CompanyContext,
        task_id: UUID,
        *,
        actor_email: str,
        actor_role: str,
        version_lock: int,
        title: str | None = None,
        description: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        assignee_provided: bool = False,
        assignee_user_id: UUID | None = None,
        assignee_name: str = "",
        assignee_email: str = "",
        branch_provided: bool = False,
        branch_id: UUID | None = None,
        due_date_provided: bool = False,
        due_date: str | None = None,
        tags: list[str] | None = None,
        position: int | None = None,
    ) -> tuple[dict[str, Any], bool]: ...

    def delete_task(
        self,
        ctx: CompanyContext,
        task_id: UUID,
        *,
        actor_email: str,
        actor_role: str,
    ) -> dict[str, Any]: ...

    def add_comment(
        self,
        ctx: CompanyContext,
        task_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...
