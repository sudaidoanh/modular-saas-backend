from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, text

from app.organization.audit.infrastructure.repository import SqlAlchemyAuditRepository
from app.organization.kanban.domain.rules import KANBAN_TASK_STATUSES
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session, control_session

_TASK_SELECT_SQL = (
    "SELECT t.id, t.company_id, t.branch_id, b.name AS branch_name, "
    "t.task_number, t.title, t.description, t.status, t.priority, "
    "t.assignee_user_id, t.assignee_name, t.assignee_email, "
    "t.due_date, t.tags_json, t.position, t.version_lock, "
    "t.created_by_email, t.created_at, t.updated_at, "
    "COALESCE(c.comment_count, 0) AS comment_count "
    "FROM kanban_tasks t "
    "LEFT JOIN branches b ON b.id = t.branch_id "
    "LEFT JOIN ("
    "    SELECT task_id, COUNT(*)::int AS comment_count "
    "    FROM kanban_task_comments "
    "    GROUP BY task_id"
    ") c ON c.task_id = t.id"
)


def _serialize_task(row: Any) -> dict[str, Any]:
    raw_tags = row["tags_json"]
    tags = [str(tag) for tag in raw_tags] if isinstance(raw_tags, list) else []
    return {
        "id": str(row["id"]),
        "company_id": str(row["company_id"]),
        "branch_id": str(row["branch_id"]) if row["branch_id"] is not None else None,
        "branch_name": str(row["branch_name"]) if row["branch_name"] is not None else None,
        "task_number": str(row["task_number"]),
        "title": str(row["title"]),
        "description": str(row["description"] or ""),
        "status": str(row["status"]),
        "priority": str(row["priority"]),
        "assignee_user_id": (
            str(row["assignee_user_id"]) if row["assignee_user_id"] is not None else None
        ),
        "assignee_name": str(row["assignee_name"] or ""),
        "assignee_email": str(row["assignee_email"] or ""),
        "due_date": str(row["due_date"]) if row["due_date"] is not None else None,
        "tags": tags,
        "position": int(row["position"]),
        "comment_count": int(row["comment_count"] or 0),
        "version_lock": int(row["version_lock"]),
        "created_by_email": str(row["created_by_email"]),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


def _serialize_comment(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "company_id": str(row["company_id"]),
        "task_id": str(row["task_id"]),
        "author_user_id": (
            str(row["author_user_id"]) if row["author_user_id"] is not None else None
        ),
        "author_email": str(row["author_email"]),
        "author_name": str(row["author_name"]),
        "body": str(row["body"]),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


class SqlAlchemyTenantKanbanRepository:
    @staticmethod
    def _fetch_task_row(conn: Connection, task_id: UUID) -> dict[str, Any] | None:
        row = (
            conn.execute(
                text(f"{_TASK_SELECT_SQL} WHERE t.id = :tid"),
                {"tid": task_id},
            )
            .mappings()
            .first()
        )
        return _serialize_task(row) if row is not None else None

    @staticmethod
    def _assert_branch_exists(conn: Connection, branch_id: UUID) -> None:
        found = conn.execute(
            text("SELECT id FROM branches WHERE id = :bid AND is_active = TRUE"),
            {"bid": branch_id},
        ).first()
        if found is None:
            raise NotFoundError(f"Branch '{branch_id}' not found")

    def list_assignees(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT u.id AS user_id, u.email, u.full_name, m.role "
                        "FROM public.company_memberships m "
                        "JOIN public.users u ON u.id = m.user_id "
                        "WHERE m.company_id = :cid "
                        "AND u.is_platform_admin = FALSE "
                        "AND m.is_temp_maintenance = FALSE "
                        "AND m.role <> 'maintenance_tech' "
                        "AND m.revoked_at IS NULL "
                        "AND (m.expires_at IS NULL OR m.expires_at > NOW()) "
                        "ORDER BY u.full_name ASC, u.email ASC"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .all()
            )
        return [
            {
                "user_id": str(r["user_id"]),
                "email": str(r["email"]),
                "full_name": str(r["full_name"]),
                "role": str(r["role"]),
            }
            for r in rows
        ]

    def get_active_member(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any] | None:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT u.id AS user_id, u.email, u.full_name, m.role "
                        "FROM public.company_memberships m "
                        "JOIN public.users u ON u.id = m.user_id "
                        "WHERE m.company_id = :cid AND m.user_id = :uid "
                        "AND u.is_platform_admin = FALSE "
                        "AND m.is_temp_maintenance = FALSE "
                        "AND m.role <> 'maintenance_tech' "
                        "AND m.revoked_at IS NULL "
                        "AND (m.expires_at IS NULL OR m.expires_at > NOW())"
                    ),
                    {"cid": ctx.company_id, "uid": target_user_id},
                )
                .mappings()
                .first()
            )
        if not row:
            return None
        return {
            "user_id": str(row["user_id"]),
            "email": str(row["email"]),
            "full_name": str(row["full_name"]),
            "role": str(row["role"]),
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
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if priority is not None:
            where_clauses.append("t.priority = :priority_val")
            params["priority_val"] = priority
        if assignee_user_id is not None:
            where_clauses.append("t.assignee_user_id = :assignee_uid")
            params["assignee_uid"] = assignee_user_id
        if branch_id is not None:
            where_clauses.append("t.branch_id = :branch_uid")
            params["branch_uid"] = branch_id
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(t.task_number ILIKE :q_num OR t.title ILIKE :q_title "
                "OR t.description ILIKE :q_desc OR t.assignee_name ILIKE :q_aname "
                "OR t.assignee_email ILIKE :q_aemail OR t.tags_json::text ILIKE :q_tags)"
            )
            params["q_num"] = pattern
            params["q_title"] = pattern
            params["q_desc"] = pattern
            params["q_aname"] = pattern
            params["q_aemail"] = pattern
            params["q_tags"] = pattern

        where_sql = "WHERE " + " AND ".join(where_clauses)
        with company_session(ctx) as conn:
            task_rows = (
                conn.execute(
                    text(
                        f"{_TASK_SELECT_SQL} {where_sql} "
                        "ORDER BY t.position ASC, t.created_at ASC, t.id ASC "
                        "LIMIT 500"
                    ),
                    params,
                )
                .mappings()
                .all()
            )
            branch_rows = (
                conn.execute(
                    text(
                        "SELECT id, name, code FROM branches "
                        "WHERE is_active = TRUE "
                        "ORDER BY is_headquarters DESC, name ASC"
                    )
                )
                .mappings()
                .all()
            )

        tasks = [_serialize_task(r) for r in task_rows]
        columns: dict[str, list[dict[str, Any]]] = {status: [] for status in KANBAN_TASK_STATUSES}
        for task in tasks:
            st = task["status"]
            if st in columns:
                columns[st].append(task)
            else:
                columns["todo"].append(task)

        column_counts = {col: len(items) for col, items in columns.items()}
        assignees = self.list_assignees(ctx)
        branches = [
            {
                "id": str(r["id"]),
                "name": str(r["name"]),
                "code": str(r["code"]),
            }
            for r in branch_rows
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
                self._assert_branch_exists(conn, branch_id)
            next_pos = int(
                conn.execute(
                    text(
                        "SELECT COALESCE(MAX(position), -1) + 1 "
                        "FROM kanban_tasks WHERE status = :status_pos"
                    ),
                    {"status_pos": status},
                ).scalar_one()
            )
            conn.execute(
                text(
                    "INSERT INTO kanban_tasks "
                    "(id, company_id, branch_id, task_number, title, description, "
                    "status, priority, assignee_user_id, assignee_name, assignee_email, "
                    "due_date, tags_json, position, version_lock, created_by_email) "
                    "VALUES (:id, :cid, :bid, :tnum, :title, :desc, :status_ins, "
                    ":priority_ins, :auid, :aname, :aemail, :due_date, "
                    "CAST(:tags_json AS jsonb), :pos, 1, :creator_email)"
                ),
                {
                    "id": task_id,
                    "cid": ctx.company_id,
                    "bid": branch_id,
                    "tnum": task_number,
                    "title": title,
                    "desc": description,
                    "status_ins": status,
                    "priority_ins": priority,
                    "auid": assignee_user_id,
                    "aname": assignee_name,
                    "aemail": assignee_email,
                    "due_date": due_date,
                    "tags_json": json.dumps(tags),
                    "pos": next_pos,
                    "creator_email": actor_email,
                },
            )
            created = self._fetch_task_row(conn, task_id)
            assert created is not None
            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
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
        with company_session(ctx) as conn:
            task = self._fetch_task_row(conn, task_id)
            if task is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")
        return task

    def get_task_detail(self, ctx: CompanyContext, task_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            task = self._fetch_task_row(conn, task_id)
            if task is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")
            comment_rows = (
                conn.execute(
                    text(
                        "SELECT id, company_id, task_id, author_user_id, author_email, "
                        "author_name, body, created_at "
                        "FROM kanban_task_comments "
                        "WHERE task_id = :tid "
                        "ORDER BY created_at ASC, id ASC"
                    ),
                    {"tid": task_id},
                )
                .mappings()
                .all()
            )
        return {
            "task": task,
            "comments": [_serialize_comment(r) for r in comment_rows],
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
            existing = self._fetch_task_row(conn, task_id)
            if existing is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")

            current_version = int(existing["version_lock"])
            if current_version != int(version_lock):
                raise ConflictError(
                    f"Stale task version: expected v{version_lock}, "
                    f"current v{current_version} — reload and retry"
                )

            if branch_provided and branch_id is not None:
                self._assert_branch_exists(conn, branch_id)

            set_clauses: list[str] = []
            params: dict[str, Any] = {
                "tid": task_id,
                "expected_ver": int(version_lock),
            }

            if title is not None:
                set_clauses.append("title = :title_set")
                params["title_set"] = title
            if description is not None:
                set_clauses.append("description = :desc_set")
                params["desc_set"] = description
            if status is not None:
                set_clauses.append("status = :status_set")
                params["status_set"] = status
            if priority is not None:
                set_clauses.append("priority = :priority_set")
                params["priority_set"] = priority
            if assignee_provided:
                if assignee_user_id is None:
                    set_clauses.append("assignee_user_id = NULL")
                    set_clauses.append("assignee_name = ''")
                    set_clauses.append("assignee_email = ''")
                else:
                    set_clauses.append("assignee_user_id = :auid_set")
                    set_clauses.append("assignee_name = :aname_set")
                    set_clauses.append("assignee_email = :aemail_set")
                    params["auid_set"] = assignee_user_id
                    params["aname_set"] = assignee_name
                    params["aemail_set"] = assignee_email
            if branch_provided:
                if branch_id is None:
                    set_clauses.append("branch_id = NULL")
                else:
                    set_clauses.append("branch_id = :bid_set")
                    params["bid_set"] = branch_id
            if due_date_provided:
                if due_date is None:
                    set_clauses.append("due_date = NULL")
                else:
                    set_clauses.append("due_date = :due_date_set")
                    params["due_date_set"] = due_date
            if tags is not None:
                set_clauses.append("tags_json = CAST(:tags_json_set AS jsonb)")
                params["tags_json_set"] = json.dumps(tags)
            if position is not None:
                set_clauses.append("position = :pos_set")
                params["pos_set"] = int(position)

            if not set_clauses:
                return existing, False

            set_clauses.append("version_lock = version_lock + 1")
            set_clauses.append("updated_at = NOW()")

            updated_id = conn.execute(
                text(
                    f"UPDATE kanban_tasks SET {', '.join(set_clauses)} "
                    "WHERE id = :tid AND version_lock = :expected_ver "
                    "RETURNING id"
                ),
                params,
            ).first()
            if updated_id is None:
                raise ConflictError("Concurrent task update detected — reload and retry")

            updated = self._fetch_task_row(conn, task_id)
            assert updated is not None
            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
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
            deleted = (
                conn.execute(
                    text(
                        "DELETE FROM kanban_tasks WHERE id = :tid "
                        "RETURNING id, task_number, title, branch_id"
                    ),
                    {"tid": task_id},
                )
                .mappings()
                .first()
            )
            if deleted is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")
            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="kanban.task_deleted",
                resource_type="kanban_task",
                resource_id=str(task_id),
                branch_id=(
                    UUID(str(deleted["branch_id"])) if deleted["branch_id"] is not None else None
                ),
                metadata={
                    "task_number": str(deleted["task_number"]),
                    "title": str(deleted["title"]),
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
            task = self._fetch_task_row(conn, task_id)
            if task is None:
                raise NotFoundError(f"Kanban task '{task_id}' not found")

            row = (
                conn.execute(
                    text(
                        "INSERT INTO kanban_task_comments "
                        "(id, company_id, task_id, author_user_id, author_email, "
                        "author_name, body) "
                        "VALUES (:id, :cid, :tid, :auid, :aemail, :aname, :body) "
                        "RETURNING id, company_id, task_id, author_user_id, author_email, "
                        "author_name, body, created_at"
                    ),
                    {
                        "id": comment_id,
                        "cid": ctx.company_id,
                        "tid": task_id,
                        "auid": principal.user_id,
                        "aemail": principal.email,
                        "aname": principal.full_name,
                        "body": body,
                    },
                )
                .mappings()
                .one()
            )
            conn.execute(
                text("UPDATE kanban_tasks SET updated_at = NOW() WHERE id = :tid"),
                {"tid": task_id},
            )
        return task, _serialize_comment(row)
