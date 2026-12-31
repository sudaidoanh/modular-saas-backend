from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response

from app.organization.kanban.application.service import TenantKanbanApplicationService
from app.organization.kanban.presentation.schemas import (
    KanbanTaskCommentCreateRequest,
    KanbanTaskCreateRequest,
    KanbanTaskUpdateRequest,
)
from app.organization.kanban.presentation.validators import (
    require_kanban_write_access,
    validate_board_filters,
    validate_comment_body,
    validate_task_create,
    validate_task_update,
)
from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter(prefix="/api/admin/kanban", tags=["kanban"])


@router.get("/board")
def get_tenant_kanban_board(
    priority: str | None = None,
    assignee_user_id: str | None = None,
    branch_id: str | None = None,
    q: str | None = None,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        norm_priority, norm_assignee, norm_branch = validate_board_filters(
            priority,
            assignee_user_id,
            branch_id,
        )
        return TenantKanbanApplicationService().get_board(
            ctx,
            priority=norm_priority,
            assignee_user_id=norm_assignee,
            branch_id=norm_branch,
            q=q,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/tasks", status_code=201)
def create_tenant_kanban_task(
    body: KanbanTaskCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        require_kanban_write_access(principal, ctx.slug)
        title, desc, status, priority, due_date, tags = validate_task_create(
            title=body.title,
            description=body.description,
            status=body.status,
            priority=body.priority,
            due_date=body.due_date,
            tags=body.tags,
        )
        payload = body.model_dump(mode="json")
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/kanban/tasks",
            payload,
            response,
            lambda: TenantKanbanApplicationService().create_task(
                ctx,
                principal,
                title=title,
                description=desc,
                status=status,
                priority=priority,
                assignee_user_id=body.assignee_user_id,
                branch_id=body.branch_id,
                due_date=due_date,
                tags=tags,
            ),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/tasks/{task_id}")
def get_tenant_kanban_task_detail(
    task_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        return TenantKanbanApplicationService().get_task_detail(ctx, task_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/tasks/{task_id}")
def update_tenant_kanban_task(
    task_id: UUID,
    body: KanbanTaskUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        require_kanban_write_access(principal, ctx.slug)
        validated = validate_task_update(
            fields_set=set(body.model_fields_set),
            title=body.title,
            description=body.description,
            status=body.status,
            priority=body.priority,
            assignee_user_id=body.assignee_user_id,
            branch_id=body.branch_id,
            due_date=body.due_date,
            tags=body.tags,
            position=body.position,
        )
        return TenantKanbanApplicationService().update_task(
            ctx,
            principal,
            task_id,
            version_lock=body.version_lock,
            title=validated["title"],
            description=validated["description"],
            status=validated["status"],
            priority=validated["priority"],
            assignee_provided=validated["assignee_provided"],
            assignee_user_id=validated["assignee_user_id"],
            branch_provided=validated["branch_provided"],
            branch_id=validated["branch_id"],
            due_date_provided=validated["due_date_provided"],
            due_date=validated["due_date"],
            tags=validated["tags"],
            position=validated["position"],
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/tasks/{task_id}")
def delete_tenant_kanban_task(
    task_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        require_kanban_write_access(principal, ctx.slug)
        return TenantKanbanApplicationService().delete_task(ctx, principal, task_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/tasks/{task_id}/comments", status_code=201)
def create_tenant_kanban_task_comment(
    task_id: UUID,
    body: KanbanTaskCommentCreateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        require_kanban_write_access(principal, ctx.slug)
        clean_body = validate_comment_body(body.body)
        return TenantKanbanApplicationService().add_comment(
            ctx,
            principal,
            task_id,
            body=clean_body,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
