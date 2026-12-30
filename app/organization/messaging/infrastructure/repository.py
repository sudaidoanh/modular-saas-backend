from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session, control_session

_TICKET_COLUMNS = (
    "id, ticket_number, company_id, company_slug, company_name, "
    "created_by_user_id, created_by_email, subject, description, "
    "category, priority, module_code, status, assignee_user_id, "
    "assignee_email, assignee_name, resolution_summary, version_lock, "
    "created_at, updated_at"
)


def _serialize_tenant_message(row: Any) -> dict[str, Any]:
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


class SqlAlchemyTenantMessagingRepository:
    def list_contacts(self, ctx: CompanyContext, *, current_user_id: UUID) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT u.id AS user_id, u.email, u.full_name, "
                        "m.role, m.is_temp_maintenance "
                        "FROM public.company_memberships m "
                        "JOIN public.users u ON u.id = m.user_id "
                        "WHERE m.company_id = :cid "
                        "AND u.is_platform_admin = FALSE "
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
                "is_temp_maintenance": bool(r["is_temp_maintenance"]),
                "is_self": UUID(str(r["user_id"])) == current_user_id,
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

    def list_messages(
        self,
        ctx: CompanyContext,
        *,
        room_key: str,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total = int(
                conn.execute(
                    text("SELECT COUNT(*) FROM tenant_messages WHERE room_key = :rk"),
                    {"rk": room_key},
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT id, room_key, sender_user_id, sender_email, sender_name, "
                        "recipient_user_id, body, created_at "
                        "FROM tenant_messages "
                        "WHERE room_key = :rk "
                        "ORDER BY created_at DESC, id DESC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {"rk": room_key, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
        return [_serialize_tenant_message(r) for r in rows], total

    def create_message(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        room_key: str,
        recipient_user_id: UUID | None,
        body: str,
    ) -> dict[str, Any]:
        msg_id = uuid4()
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "INSERT INTO tenant_messages "
                        "(id, company_id, room_key, sender_user_id, sender_email, sender_name, "
                        "recipient_user_id, body) "
                        "VALUES (:id, :cid, :rk, :suid, :semail, :sname, :ruid, :body) "
                        "RETURNING id, room_key, sender_user_id, sender_email, sender_name, "
                        "recipient_user_id, body, created_at"
                    ),
                    {
                        "id": msg_id,
                        "cid": ctx.company_id,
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
        return _serialize_tenant_message(row)

    def list_support_tickets(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        priority: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses = ["company_id = :cid"]
        params: dict[str, Any] = {"cid": ctx.company_id}
        if status:
            where_clauses.append("status = :status_val")
            params["status_val"] = status
        if priority:
            where_clauses.append("priority = :priority_val")
            params["priority_val"] = priority

        where_sql = "WHERE " + " AND ".join(where_clauses)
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

    def create_support_ticket(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        subject: str,
        description: str,
        category: str,
        priority: str,
        module_code: str,
    ) -> dict[str, Any]:
        ticket_id = uuid4()
        ticket_number = f"TKT-{uuid4().hex[:8].upper()}"
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "INSERT INTO public.support_tickets "
                        "(id, ticket_number, company_id, company_slug, company_name, "
                        "created_by_user_id, created_by_email, subject, description, "
                        "category, priority, module_code, status) "
                        "VALUES (:id, :tnum, :cid, :cslug, :cname, :uid, :uemail, "
                        ":subj, :desc, :cat, :pri, :mcode, 'new') "
                        f"RETURNING {_TICKET_COLUMNS}"
                    ),
                    {
                        "id": ticket_id,
                        "tnum": ticket_number,
                        "cid": ctx.company_id,
                        "cslug": ctx.slug,
                        "cname": ctx.name,
                        "uid": principal.user_id,
                        "uemail": principal.email,
                        "subj": subject,
                        "desc": description,
                        "cat": category,
                        "pri": priority,
                        "mcode": module_code,
                    },
                )
                .mappings()
                .one()
            )
            if description:
                conn.execute(
                    text(
                        "INSERT INTO public.support_ticket_messages "
                        "(id, ticket_id, sender_realm, sender_user_id, sender_email, "
                        "sender_name, body) "
                        "VALUES (:mid, :tid, 'tenant', :uid, :uemail, :uname, :body)"
                    ),
                    {
                        "mid": uuid4(),
                        "tid": ticket_id,
                        "uid": principal.user_id,
                        "uemail": principal.email,
                        "uname": principal.full_name,
                        "body": description,
                    },
                )
        return _serialize_ticket(row)

    def get_support_ticket_detail(self, ctx: CompanyContext, ticket_id: UUID) -> dict[str, Any]:
        with control_session() as conn:
            ticket_row = (
                conn.execute(
                    text(
                        f"SELECT {_TICKET_COLUMNS} FROM public.support_tickets "
                        "WHERE id = :tid AND company_id = :cid"
                    ),
                    {"tid": ticket_id, "cid": ctx.company_id},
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

    def append_tenant_ticket_message(
        self,
        ctx: CompanyContext,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        msg_id = uuid4()
        with control_session() as conn:
            ticket_row = (
                conn.execute(
                    text(
                        f"SELECT {_TICKET_COLUMNS} FROM public.support_tickets "
                        "WHERE id = :tid AND company_id = :cid"
                    ),
                    {"tid": ticket_id, "cid": ctx.company_id},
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
                        "VALUES (:mid, :tid, 'tenant', :uid, :uemail, :uname, :body) "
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
