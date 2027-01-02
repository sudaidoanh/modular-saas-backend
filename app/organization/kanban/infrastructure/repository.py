from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, Text, cast, delete, func, insert, or_, select, update

from app.organization.audit.public import record_audit_event
from app.organization.branches.public import (
    get_branch_by_id,
    get_branches_by_ids,
    list_active_branches,
)
from app.organization.identity.public import (
    get_active_company_member,
    list_active_company_members,
)
from app.organization.kanban.domain.rules import KANBAN_TASK_STATUSES
from app.organization.kanban.infrastructure.models import (
    KanbanTaskCommentModel,
    KanbanTaskModel,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)


def _serialize_task(
    model: KanbanTaskModel,
    *,
    branch_name: str | None,
    comment_count: int,
) -> dict[str, Any]:
    raw_tags = model.tags_json
    tags = [str(tag) for tag in raw_tags] if isinstance(raw_tags, list) else []
    return {
        "id": str(model.id),
        "company_id": str(model.company_id),
        "branch_id": str(model.branch_id) if model.branch_id is not None else None,
        "branch_name": branch_name,
        "task_number": str(model.task_number),
        "title": str(model.title),
        "description": str(model.description or ""),
        "status": str(model.status),
        "priority": str(model.priority),
        "assignee_user_id": (
            str(model.assignee_user_id) if model.assignee_user_id is not None else None
        ),
        "assignee_name": str(model.assignee_name or ""),
        "assignee_email": str(model.assignee_email or ""),
        "due_date": str(model.due_date) if model.due_date is not None else None,
        "tags": tags,
        "position": int(model.position),
        "comment_count": int(comment_count),
        "version_lock": int(model.version_lock),
        "created_by_email": str(model.created_by_email),
        "created_at": model.created_at.isoformat() if model.created_at else None,
        "updated_at": model.updated_at.isoformat() if model.updated_at else None,
    }


def _serialize_comment(model: KanbanTaskCommentModel) -> dict[str, Any]:
    return {
        "id": str(model.id),
        "company_id": str(model.company_id),
        "task_id": str(model.task_id),
        "author_user_id": (str(model.author_user_id) if model.author_user_id is not None else None),
        "author_email": str(model.author_email),
        "author_name": str(model.author_name),
        "body": str(model.body),
        "created_at": model.created_at.isoformat() if model.created_at else None,
    }


class SqlAlchemyTenantKanbanRepository:
    @staticmethod
    def _enrich_tasks(
        ctx: CompanyContext,
        conn: Connection,
        models: Sequence[KanbanTaskModel],
    ) -> list[dict[str, Any]]:
        if not models:
            return []
        task_ids = [m.id for m in models]
        branch_ids = [m.branch_id for m in models if m.branch_id is not None]
        branch_map = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}

        count_rows = (
            orm_session(conn)
            .execute(
                select(KanbanTaskCommentModel.task_id, func.count())
                .where(KanbanTaskCommentModel.task_id.in_(task_ids))
                .group_by(KanbanTaskCommentModel.task_id)
            )
            .all()
        )
        comment_counts: dict[UUID, int] = {row[0]: int(row[1]) for row in count_rows}

        return [
            _serialize_task(
                m,
                branch_name=(
                    str(branch_map[m.branch_id]["name"])
                    if m.branch_id is not None and m.branch_id in branch_map
                    else None
                ),
                comment_count=comment_counts.get(m.id, 0),
            )
            for m in models
        ]

    def _fetch_task_row(
        self, ctx: CompanyContext, conn: Connection, task_id: UUID
    ) -> dict[str, Any] | None:
        model = orm_session(conn).scalar(
            select(KanbanTaskModel).where(KanbanTaskModel.id == task_id)
        )
        if model is None:
            return None
        return self._enrich_tasks(ctx, conn, [model])[0]

    @staticmethod
    def _assert_branch_exists(ctx: CompanyContext, conn: Connection, branch_id: UUID) -> None:
        branch = get_branch_by_id(ctx, branch_id, conn=conn)
        if branch is None or not bool(branch.get("is_active", False)):
            raise NotFoundError(f"Branch '{branch_id}' not found")

    def count_tasks(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> int:
            return int(
                orm_session(active_conn).scalar(select(func.count()).select_from(KanbanTaskModel))
                or 0
            )

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def list_assignees(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        members = list_active_company_members(ctx.company_id, exclude_temp_maintenance=True)
        return [
            {
                "user_id": str(m["user_id"]),
                "email": str(m["email"]),
                "full_name": str(m["full_name"]),
                "role": str(m["role"]),
            }
            for m in members
        ]

    def get_active_member(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any] | None:
        member = get_active_company_member(
            ctx.company_id, target_user_id, exclude_temp_maintenance=True
        )
        if member is None:
            return None
        return {
            "user_id": str(member["user_id"]),
            "email": str(member["email"]),
            "full_name": str(member["full_name"]),
            "role": str(member["role"]),
        }

    def get_board(
        self,
        ctx: CompanyContext,
        *,
        priority: str | None = None,
        assignee_user_id: UUID | None = None,
        branch_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        stmt = select(KanbanTaskModel)
        if priority is not None:
            stmt = stmt.where(KanbanTaskModel.priority == priority)
        if assignee_user_id is not None:
            stmt = stmt.where(KanbanTaskModel.assignee_user_id == assignee_user_id)
        if branch_id is not None:
            stmt = stmt.where(KanbanTaskModel.branch_id == branch_id)
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            stmt = stmt.where(
                or_(
                    KanbanTaskModel.task_number.ilike(pattern),
                    KanbanTaskModel.title.ilike(pattern),
                    KanbanTaskModel.description.ilike(pattern),
                    KanbanTaskModel.assignee_name.ilike(pattern),
                    KanbanTaskModel.assignee_email.ilike(pattern),
                    cast(KanbanTaskModel.tags_json, Text).ilike(pattern),
                )
            )

        with company_read_only_session(ctx) as conn:
            task_models = list(
                orm_session(conn)
                .scalars(
                    stmt.order_by(
                        KanbanTaskModel.position.asc(),
                        KanbanTaskModel.created_at.asc(),
                        KanbanTaskModel.id.asc(),
                    ).limit(500)
                )
                .all()
            )
            tasks = self._enrich_tasks(ctx, conn, task_models)
            active_branches = list_active_branches(ctx, conn=conn)

        columns: dict[str, list[dict[str, Any]]] = {status: [] for status in KANBAN_TASK_STATUSES}
        for task in tasks:
            st = task["status"]
            if st in columns:
                columns[st].append(task)
            else:
                columns["todo"].append(task)

        column_counts = {col: len(items) for col, items in columns.items()}
        assignees = self.list_assignees(ctx)
        sorted_branches = sorted(
            active_branches,
            key=lambda b: (not bool(b.get("is_headquarters", False)), str(b.get("name", ""))),
        )
        branches = [
            {
                "id": str(b["id"]),
                "name": str(b["name"]),
                "code": str(b["code"]),
            }
            for b in sorted_branches
        ]
        return {
            "statuses": list(KANBAN_TASK_STATUSES),
            "columns": columns,
            "column_counts": column_counts,
            "total": len(tasks),
            "assignees": assignees,
            "branches": branches,
        }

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
    ) -> dict[str, Any]:
        task_id = uuid4()
        task_number = f"TSK-{uuid4().hex[:8].upper()}"
        with company_session(ctx) as conn:
            if branch_id is not None:
                self._assert_branch_exists(ctx, conn, branch_id)
            db = orm_session(conn)
            max_pos = db.scalar(
                select(func.coalesce(func.max(KanbanTaskModel.position), -1)).where(
                    KanbanTaskModel.status == status
                )
            )
            next_pos = int(max_pos if max_pos is not None else -1) + 1
            db.execute(
                insert(KanbanTaskModel).values(
                    id=task_id,
                    company_id=ctx.company_id,
                    branch_id=branch_id,
                    task_number=task_number,
                    title=title,
                    description=description,
                    status=status,
                    priority=priority,
                    assignee_user_id=assignee_user_id,
                    assignee_name=assignee_name,
                    assignee_email=assignee_email,
                    due_date=due_date,
                    tags_json=list(tags),
                    position=next_pos,
                    version_lock=1,
                    created_by_email=actor_email,
                )
            )
            created = self._fetch_task_row(ctx, conn, task_id)
            assert created is not None
            record_audit_event(
                ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="kanban.task_created",
                resource_type="kanban_task",
                resource_id=created["id"],
                branch_id=branch_id,
                metadata={
                    "task_number": created["task_number"],
                    "title": created["title"],
                    "status": created["status"],
                    "priority": created["priority"],
                },
                conn=conn,
            )
        return created

    def get_task(self, ctx: CompanyContext, task_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            task = self._fetch_task_row(ctx, conn, task_id)
            if task is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")
        return task

    def get_task_detail(self, ctx: CompanyContext, task_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            task = self._fetch_task_row(ctx, conn, task_id)
            if task is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")
            comment_models = (
                orm_session(conn)
                .scalars(
                    select(KanbanTaskCommentModel)
                    .where(KanbanTaskCommentModel.task_id == task_id)
                    .order_by(
                        KanbanTaskCommentModel.created_at.asc(),
                        KanbanTaskCommentModel.id.asc(),
                    )
                )
                .all()
            )
        return {
            "task": task,
            "comments": [_serialize_comment(c) for c in comment_models],
        }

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
    ) -> tuple[dict[str, Any], bool]:
        with company_session(ctx) as conn:
            existing = self._fetch_task_row(ctx, conn, task_id)
            if existing is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")

            current_version = int(existing["version_lock"])
            if current_version != int(version_lock):
                raise ConflictError(
                    f"Stale task version: expected v{version_lock}, "
                    f"current v{current_version} — reload and retry"
                )

            if branch_provided and branch_id is not None:
                self._assert_branch_exists(ctx, conn, branch_id)

            values: dict[str, Any] = {}
            if title is not None:
                values["title"] = title
            if description is not None:
                values["description"] = description
            if status is not None:
                values["status"] = status
            if priority is not None:
                values["priority"] = priority
            if assignee_provided:
                if assignee_user_id is None:
                    values["assignee_user_id"] = None
                    values["assignee_name"] = ""
                    values["assignee_email"] = ""
                else:
                    values["assignee_user_id"] = assignee_user_id
                    values["assignee_name"] = assignee_name
                    values["assignee_email"] = assignee_email
            if branch_provided:
                values["branch_id"] = branch_id
            if due_date_provided:
                values["due_date"] = due_date
            if tags is not None:
                values["tags_json"] = list(tags)
            if position is not None:
                values["position"] = int(position)

            if not values:
                return existing, False

            updated_id = orm_session(conn).scalar(
                update(KanbanTaskModel)
                .where(
                    KanbanTaskModel.id == task_id,
                    KanbanTaskModel.version_lock == int(version_lock),
                )
                .values(
                    **values,
                    version_lock=KanbanTaskModel.version_lock + 1,
                    updated_at=func.now(),
                )
                .returning(KanbanTaskModel.id)
            )
            if updated_id is None:
                raise ConflictError("Concurrent task update detected — reload and retry")

            updated = self._fetch_task_row(ctx, conn, task_id)
            assert updated is not None
            record_audit_event(
                ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="kanban.task_updated",
                resource_type="kanban_task",
                resource_id=updated["id"],
                branch_id=UUID(updated["branch_id"]) if updated["branch_id"] else None,
                metadata={
                    "task_number": updated["task_number"],
                    "status": updated["status"],
                    "priority": updated["priority"],
                    "version_lock": updated["version_lock"],
                },
                conn=conn,
            )
        return updated, True

    def delete_task(
        self,
        ctx: CompanyContext,
        task_id: UUID,
        *,
        actor_email: str,
        actor_role: str,
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            deleted = orm_session(conn).scalar(
                delete(KanbanTaskModel)
                .where(KanbanTaskModel.id == task_id)
                .returning(KanbanTaskModel)
            )
            if deleted is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")
            record_audit_event(
                ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="kanban.task_deleted",
                resource_type="kanban_task",
                resource_id=str(task_id),
                branch_id=deleted.branch_id,
                metadata={
                    "task_number": str(deleted.task_number),
                    "title": str(deleted.title),
                },
                conn=conn,
            )
        return {"deleted": True, "id": str(task_id)}

    def add_comment(
        self,
        ctx: CompanyContext,
        task_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        comment_id = uuid4()
        with company_session(ctx) as conn:
            task = self._fetch_task_row(ctx, conn, task_id)
            if task is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")

            db = orm_session(conn)
            comment = db.scalars(
                insert(KanbanTaskCommentModel)
                .values(
                    id=comment_id,
                    company_id=ctx.company_id,
                    task_id=task_id,
                    author_user_id=principal.user_id,
                    author_email=principal.email,
                    author_name=principal.full_name,
                    body=body,
                )
                .returning(KanbanTaskCommentModel)
            ).one()
            db.execute(
                update(KanbanTaskModel)
                .where(KanbanTaskModel.id == task_id)
                .values(updated_at=func.now())
            )
        return task, _serialize_comment(comment)
