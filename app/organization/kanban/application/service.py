from __future__ import annotations

from typing import Any
from uuid import UUID

from app.organization.kanban.domain.ports import TenantKanbanRepositoryPort
from app.organization.kanban.domain.rules import can_delete_kanban_task
from app.shared_kernel.domain.exceptions import ForbiddenRoleError, NotFoundError
from app.shared_kernel.domain.ports import NotificationHubPort
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class TenantKanbanApplicationService:
    def __init__(
        self,
        repo: TenantKanbanRepositoryPort,
        *,
        notifications: NotificationHubPort,
    ) -> None:
        self._repo = repo
        self._notifications = notifications

    @staticmethod
    def _actor_role_str(principal: AuthPrincipal, ctx: CompanyContext) -> str:
        role = principal.role_for_company(ctx.slug)
        return role.value if role else ""

    def get_board(
        self,
        ctx: CompanyContext,
        *,
        priority: str | None = None,
        assignee_user_id: UUID | None = None,
        branch_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        return self._repo.get_board(
            ctx,
            priority=priority,
            assignee_user_id=assignee_user_id,
            branch_id=branch_id,
            q=q,
        )

    def create_task(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        *,
        title: str,
        description: str,
        status: str,
        priority: str,
        assignee_user_id: UUID | None,
        branch_id: UUID | None,
        due_date: str | None,
        tags: list[str],
    ) -> dict[str, Any]:
        assignee_name = ""
        assignee_email = ""
        if assignee_user_id is not None:
            member = self._repo.get_active_member(ctx, assignee_user_id)
            if member is None:
                raise NotFoundError(
                    f"Assignee '{assignee_user_id}' is not an active member of '{ctx.slug}'"
                )
            assignee_name = str(member["full_name"])
            assignee_email = str(member["email"])

        task = self._repo.create_task(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            title=title,
            description=description,
            status=status,
            priority=priority,
            assignee_user_id=assignee_user_id,
            assignee_name=assignee_name,
            assignee_email=assignee_email,
            branch_id=branch_id,
            due_date=due_date,
            tags=tags,
        )
        self._notifications.publish_tenant(
            ctx.slug,
            "kanban.task_created",
            f"New Kanban Task {task['task_number']}",
            f"{principal.full_name}: {task['title']}",
            severity="info",
            metadata={
                "task_id": task["id"],
                "task_number": task["task_number"],
                "status": task["status"],
            },
        )
        return task

    def get_task_detail(self, ctx: CompanyContext, task_id: UUID) -> dict[str, Any]:
        return self._repo.get_task_detail(ctx, task_id)

    def update_task(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        task_id: UUID,
        *,
        version_lock: int,
        title: str | None = None,
        description: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        assignee_provided: bool = False,
        assignee_user_id: UUID | None = None,
        branch_provided: bool = False,
        branch_id: UUID | None = None,
        due_date_provided: bool = False,
        due_date: str | None = None,
        tags: list[str] | None = None,
        position: int | None = None,
    ) -> dict[str, Any]:
        assignee_name = ""
        assignee_email = ""
        if assignee_provided and assignee_user_id is not None:
            member = self._repo.get_active_member(ctx, assignee_user_id)
            if member is None:
                raise NotFoundError(
                    f"Assignee '{assignee_user_id}' is not an active member of '{ctx.slug}'"
                )
            assignee_name = str(member["full_name"])
            assignee_email = str(member["email"])

        task, changed = self._repo.update_task(
            ctx,
            task_id,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            version_lock=version_lock,
            title=title,
            description=description,
            status=status,
            priority=priority,
            assignee_provided=assignee_provided,
            assignee_user_id=assignee_user_id,
            assignee_name=assignee_name,
            assignee_email=assignee_email,
            branch_provided=branch_provided,
            branch_id=branch_id,
            due_date_provided=due_date_provided,
            due_date=due_date,
            tags=tags,
            position=position,
        )
        if not changed:
            return task

        self._notifications.publish_tenant(
            ctx.slug,
            "kanban.task_updated",
            f"Kanban Task {task['task_number']} Updated",
            f"{principal.full_name} moved {task['task_number']} to {task['status']}",
            severity="info",
            metadata={
                "task_id": task["id"],
                "task_number": task["task_number"],
                "status": task["status"],
            },
        )
        return task

    def delete_task(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        task_id: UUID,
    ) -> dict[str, Any]:
        task = self._repo.get_task(ctx, task_id)
        role = principal.role_for_company(ctx.slug)
        if not can_delete_kanban_task(role, principal.email, str(task["created_by_email"])):
            raise ForbiddenRoleError(
                "Only company owners, branch managers, or the task creator can delete this task"
            )
        return self._repo.delete_task(
            ctx,
            task_id,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
        )

    def add_comment(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        task_id: UUID,
        *,
        body: str,
    ) -> dict[str, Any]:
        task, comment = self._repo.add_comment(ctx, task_id, principal=principal, body=body)
        preview = body if len(body) <= 120 else f"{body[:117]}..."
        self._notifications.publish_tenant(
            ctx.slug,
            "kanban.task_commented",
            f"Comment on {task['task_number']}",
            f"{principal.full_name}: {preview}",
            severity="info",
            metadata={
                "task_id": task["id"],
                "task_number": task["task_number"],
            },
        )
        return comment
