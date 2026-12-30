from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.shared_kernel.domain.constants import SupportTicketStatus
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError
from app.shared_kernel.domain.value_objects import AuthPrincipal
from app.shared_kernel.infrastructure.db.session import control_session

_TICKET_COLUMNS = (
    "id, ticket_number, company_id, company_slug, company_name, "
    "created_by_user_id, created_by_email, subject, description, "
    "category, priority, module_code, status, assignee_user_id, "
    "assignee_email, assignee_name, resolution_summary, version_lock, "
    "created_at, updated_at"
)


def _serialize_platform_message(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "room_key": str(row["room_key"]),
        "sender_user_id": str(row["sender_user_id"]),
        "sender_email": str(row["sender_email"]),
        "sender_name": str(row["sender_name"] or ""),
        "recipient_user_id": (
            str(row["recipient_user_id"]) if row["recipient_user_id"] is not None else None
        ),
        "body": str(row["body"]),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


def _serialize_ticket(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ticket_number": str(row["ticket_number"]),
        "company_id": str(row["company_id"]),
        "company_slug": str(row["company_slug"]),
        "company_name": str(row["company_name"]),
        "created_by_user_id": str(row["created_by_user_id"]),
        "created_by_email": str(row["created_by_email"]),
        "subject": str(row["subject"]),
        "description": str(row["description"] or ""),
        "category": str(row["category"]),
        "priority": str(row["priority"]),
        "module_code": str(row["module_code"]),
        "status": str(row["status"]),
        "assignee_user_id": (
            str(row["assignee_user_id"]) if row["assignee_user_id"] is not None else None
        ),
        "assignee_email": str(row["assignee_email"]) if row["assignee_email"] else None,
        "assignee_name": str(row["assignee_name"]) if row["assignee_name"] else None,
        "resolution_summary": str(row["resolution_summary"] or ""),
        "version_lock": int(row["version_lock"]),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


def _serialize_ticket_message(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ticket_id": str(row["ticket_id"]),
        "sender_realm": str(row["sender_realm"]),
        "sender_user_id": str(row["sender_user_id"]),
        "sender_email": str(row["sender_email"]),
        "sender_name": str(row["sender_name"] or ""),
        "body": str(row["body"]),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


class SqlAlchemyPlatformSupportRepository:
    def list_platform_contacts(self, *, current_user_id: UUID) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id AS user_id, email, full_name "
                        "FROM public.users "
                        "WHERE is_platform_admin = TRUE "
                        "ORDER BY full_name ASC, email ASC"
                    )
                )
                .mappings()
                .all()
            )
        return [
            {
                "user_id": str(r["user_id"]),
                "email": str(r["email"]),
                "full_name": str(r["full_name"]),
                "is_self": UUID(str(r["user_id"])) == current_user_id,
            }
            for r in rows
        ]

    def get_platform_admin(self, target_user_id: UUID) -> dict[str, Any] | None:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id AS user_id, email, full_name "
                        "FROM public.users "
                        "WHERE id = :uid AND is_platform_admin = TRUE"
                    ),
                    {"uid": target_user_id},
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
        }

    def list_platform_messages(
        self,
        *,
        room_key: str,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * page_size
        with control_session() as conn:
            total = int(
                conn.execute(
                    text("SELECT COUNT(*) FROM public.platform_messages WHERE room_key = :rk"),
                    {"rk": room_key},
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT id, room_key, sender_user_id, sender_email, sender_name, "
                        "recipient_user_id, body, created_at "
                        "FROM public.platform_messages "
                        "WHERE room_key = :rk "
                        "ORDER BY created_at DESC, id DESC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {"rk": room_key, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
        return [_serialize_platform_message(r) for r in rows], total

    def create_platform_message(
        self,
        *,
        principal: AuthPrincipal,
        room_key: str,
        recipient_user_id: UUID | None,
        body: str,
    ) -> dict[str, Any]:
        msg_id = uuid4()
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "INSERT INTO public.platform_messages "
                        "(id, room_key, sender_user_id, sender_email, sender_name, "
                        "recipient_user_id, body) "
                        "VALUES (:id, :rk, :suid, :semail, :sname, :ruid, :body) "
                        "RETURNING id, room_key, sender_user_id, sender_email, sender_name, "
                        "recipient_user_id, body, created_at"
                    ),
                    {
                        "id": msg_id,
                        "rk": room_key,
                        "suid": principal.user_id,
                        "semail": principal.email,
                        "sname": principal.full_name,
                        "ruid": recipient_user_id,
                        "body": body,
                    },
                )
                .mappings()
                .one()
            )
        return _serialize_platform_message(row)

    @staticmethod
    def _build_ticket_filter_sql(
        *,
        status: str | None = None,
        priority: str | None = None,
        company_slug: str | None = None,
        assignee_user_id: UUID | None = None,
        q: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if status:
            where_clauses.append("status = :status_val")
            params["status_val"] = status
        if priority:
            where_clauses.append("priority = :priority_val")
            params["priority_val"] = priority
        clean_slug = company_slug.strip().lower() if company_slug else ""
        if clean_slug:
            where_clauses.append("lower(company_slug) = :cslug_val")
            params["cslug_val"] = clean_slug
        if assignee_user_id is not None:
            where_clauses.append("assignee_user_id = :assignee_uid")
            params["assignee_uid"] = assignee_user_id
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(ticket_number ILIKE :q_num OR subject ILIKE :q_subj "
                "OR description ILIKE :q_desc OR company_name ILIKE :q_cname "
                "OR company_slug ILIKE :q_cslug OR created_by_email ILIKE :q_email)"
            )
            params["q_num"] = pattern
            params["q_subj"] = pattern
            params["q_desc"] = pattern
            params["q_cname"] = pattern
            params["q_cslug"] = pattern
            params["q_email"] = pattern
        return "WHERE " + " AND ".join(where_clauses), params

    def list_tickets(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        company_slug: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[list[dict[str, Any]], int]:
        where_sql, params = self._build_ticket_filter_sql(
            status=status,
            priority=priority,
            company_slug=company_slug,
            q=q,
        )
        offset = (page - 1) * page_size
        with control_session() as conn:
            total = int(
                conn.execute(
                    text(f"SELECT COUNT(*) FROM public.support_tickets {where_sql}"),
                    params,
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        f"SELECT {_TICKET_COLUMNS} FROM public.support_tickets {where_sql} "
                        "ORDER BY updated_at DESC, created_at DESC, id DESC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
        return [_serialize_ticket(r) for r in rows], total

    def get_kanban_board(
        self,
        *,
        current_user_id: UUID,
        priority: str | None = None,
        company_slug: str | None = None,
        assignee_user_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        where_sql, params = self._build_ticket_filter_sql(
            priority=priority,
            company_slug=company_slug,
            assignee_user_id=assignee_user_id,
            q=q,
        )
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        f"SELECT {_TICKET_COLUMNS} FROM public.support_tickets {where_sql} "
                        "ORDER BY updated_at DESC, created_at DESC, id DESC "
                        "LIMIT 500"
                    ),
                    params,
                )
                .mappings()
                .all()
            )
        tickets = [_serialize_ticket(r) for r in rows]
        columns: dict[str, list[dict[str, Any]]] = {s.value: [] for s in SupportTicketStatus}
        for ticket in tickets:
            st = ticket["status"]
            if st in columns:
                columns[st].append(ticket)
            else:
                columns[SupportTicketStatus.NEW.value].append(ticket)
        column_counts = {col: len(items) for col, items in columns.items()}
        assignees = self.list_platform_contacts(current_user_id=current_user_id)
        return {
            "columns": columns,
            "column_counts": column_counts,
            "assignees": assignees,
            "tickets": tickets,
            "total": len(tickets),
        }

    def get_ticket_detail(self, ticket_id: UUID) -> dict[str, Any]:
        with control_session() as conn:
            ticket_row = (
                conn.execute(
                    text(f"SELECT {_TICKET_COLUMNS} FROM public.support_tickets WHERE id = :tid"),
                    {"tid": ticket_id},
                )
                .mappings()
                .first()
            )
            if not ticket_row:
                raise NotFoundError(f"Support ticket '{ticket_id}' not found")
            msg_rows = (
                conn.execute(
                    text(
                        "SELECT id, ticket_id, sender_realm, sender_user_id, "
                        "sender_email, sender_name, body, created_at "
                        "FROM public.support_ticket_messages "
                        "WHERE ticket_id = :tid "
                        "ORDER BY created_at ASC, id ASC"
                    ),
                    {"tid": ticket_id},
                )
                .mappings()
                .all()
            )
        return {
            "ticket": _serialize_ticket(ticket_row),
            "messages": [_serialize_ticket_message(r) for r in msg_rows],
        }

    def update_ticket(
        self,
        ticket_id: UUID,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_provided: bool = False,
        assignee_user_id: UUID | None = None,
        assignee_email: str | None = None,
        assignee_name: str | None = None,
        resolution_summary: str | None = None,
        expected_version_lock: int | None = None,
    ) -> dict[str, Any]:
        with control_session() as conn:
            existing = (
                conn.execute(
                    text(f"SELECT {_TICKET_COLUMNS} FROM public.support_tickets WHERE id = :tid"),
                    {"tid": ticket_id},
                )
                .mappings()
                .first()
            )
            if not existing:
                raise NotFoundError(f"Support ticket '{ticket_id}' not found")

            current_version = int(existing["version_lock"])
            if expected_version_lock is not None and current_version != int(expected_version_lock):
                raise ConflictError(
                    f"Stale ticket version: expected v{expected_version_lock}, "
                    f"current v{current_version} — reload and retry"
                )

            set_clauses: list[str] = []
            params: dict[str, Any] = {"tid": ticket_id}

            if status is not None:
                set_clauses.append("status = :status_set")
                params["status_set"] = status
            if priority is not None:
                set_clauses.append("priority = :priority_set")
                params["priority_set"] = priority
            if assignee_provided:
                if assignee_user_id is None:
                    set_clauses.append("assignee_user_id = NULL")
                    set_clauses.append("assignee_email = NULL")
                    set_clauses.append("assignee_name = NULL")
                else:
                    set_clauses.append("assignee_user_id = :assignee_uid_set")
                    set_clauses.append("assignee_email = :assignee_email_set")
                    set_clauses.append("assignee_name = :assignee_name_set")
                    params["assignee_uid_set"] = assignee_user_id
                    params["assignee_email_set"] = assignee_email
                    params["assignee_name_set"] = assignee_name
            if resolution_summary is not None:
                set_clauses.append("resolution_summary = :summary_set")
                params["summary_set"] = resolution_summary

            if not set_clauses:
                return _serialize_ticket(existing)

            set_clauses.append("version_lock = version_lock + 1")
            set_clauses.append("updated_at = NOW()")

            where_sql = "WHERE id = :tid"
            if expected_version_lock is not None:
                where_sql += " AND version_lock = :expected_ver"
                params["expected_ver"] = int(expected_version_lock)

            updated = (
                conn.execute(
                    text(
                        f"UPDATE public.support_tickets SET {', '.join(set_clauses)} "
                        f"{where_sql} RETURNING {_TICKET_COLUMNS}"
                    ),
                    params,
                )
                .mappings()
                .first()
            )
            if not updated:
                raise ConflictError("Concurrent ticket update detected — reload and retry")
        return _serialize_ticket(updated)

    def append_platform_ticket_message(
        self,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        msg_id = uuid4()
        with control_session() as conn:
            ticket_row = (
                conn.execute(
                    text(f"SELECT {_TICKET_COLUMNS} FROM public.support_tickets WHERE id = :tid"),
                    {"tid": ticket_id},
                )
                .mappings()
                .first()
            )
            if not ticket_row:
                raise NotFoundError(f"Support ticket '{ticket_id}' not found")

            msg_row = (
                conn.execute(
                    text(
                        "INSERT INTO public.support_ticket_messages "
                        "(id, ticket_id, sender_realm, sender_user_id, sender_email, "
                        "sender_name, body) "
                        "VALUES (:mid, :tid, 'platform', :uid, :uemail, :uname, :body) "
                        "RETURNING id, ticket_id, sender_realm, sender_user_id, "
                        "sender_email, sender_name, body, created_at"
                    ),
                    {
                        "mid": msg_id,
                        "tid": ticket_id,
                        "uid": principal.user_id,
                        "uemail": principal.email,
                        "uname": principal.full_name,
                        "body": body,
                    },
                )
                .mappings()
                .one()
            )
            conn.execute(
                text("UPDATE public.support_tickets SET updated_at = NOW() WHERE id = :tid"),
                {"tid": ticket_id},
            )
        return _serialize_ticket(ticket_row), _serialize_ticket_message(msg_row)
