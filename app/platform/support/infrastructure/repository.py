from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, insert, or_, select, update

from app.organization.identity.public import (
    get_user_by_id,
    get_users_by_ids,
    list_platform_admins,
)
from app.platform.support.infrastructure.models import (
    PlatformMessageModel,
    SupportTicketMessageModel,
    SupportTicketModel,
)
from app.shared_kernel.domain.constants import SupportTicketStatus
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import control_read_session, control_session


def _serialize_platform_message(
    row: PlatformMessageModel,
    users_by_id: dict[UUID, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    sender_info = users_by_id.get(row.sender_user_id) if users_by_id else None
    sender_name = str(row.sender_name or "")
    if not sender_name and sender_info is not None:
        sender_name = str(sender_info.get("full_name") or "")
    return {
        "id": str(row.id),
        "room_key": str(row.room_key),
        "sender_user_id": str(row.sender_user_id),
        "sender_email": str(row.sender_email),
        "sender_name": sender_name,
        "recipient_user_id": (
            str(row.recipient_user_id) if row.recipient_user_id is not None else None
        ),
        "body": str(row.body),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _serialize_ticket(
    row: SupportTicketModel,
    users_by_id: dict[UUID, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    assignee_email = str(row.assignee_email) if row.assignee_email else None
    assignee_name = str(row.assignee_name) if row.assignee_name else None
    if row.assignee_user_id is not None and users_by_id:
        user_info = users_by_id.get(row.assignee_user_id)
        if user_info is not None:
            assignee_email = assignee_email or str(user_info["email"])
            assignee_name = assignee_name or str(user_info["full_name"])
    return {
        "id": str(row.id),
        "ticket_number": str(row.ticket_number),
        "company_id": str(row.company_id),
        "company_slug": str(row.company_slug),
        "company_name": str(row.company_name),
        "created_by_user_id": str(row.created_by_user_id),
        "created_by_email": str(row.created_by_email),
        "subject": str(row.subject),
        "description": str(row.description or ""),
        "category": str(row.category),
        "priority": str(row.priority),
        "module_code": str(row.module_code),
        "status": str(row.status),
        "assignee_user_id": (
            str(row.assignee_user_id) if row.assignee_user_id is not None else None
        ),
        "assignee_email": assignee_email,
        "assignee_name": assignee_name,
        "resolution_summary": str(row.resolution_summary or ""),
        "version_lock": int(row.version_lock),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _serialize_ticket_message(
    row: SupportTicketMessageModel,
    users_by_id: dict[UUID, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    sender_name = str(row.sender_name or "")
    if not sender_name and users_by_id:
        user_info = users_by_id.get(row.sender_user_id)
        if user_info is not None:
            sender_name = str(user_info.get("full_name") or "")
    return {
        "id": str(row.id),
        "ticket_id": str(row.ticket_id),
        "sender_realm": str(row.sender_realm),
        "sender_user_id": str(row.sender_user_id),
        "sender_email": str(row.sender_email),
        "sender_name": sender_name,
        "body": str(row.body),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


class SqlAlchemyPlatformSupportRepository:
    def list_platform_contacts(self, *, current_user_id: UUID) -> list[dict[str, Any]]:
        admins = list_platform_admins()
        return [
            {
                "user_id": str(a["id"]),
                "email": str(a["email"]),
                "full_name": str(a["full_name"]),
                "is_self": UUID(str(a["id"])) == current_user_id,
            }
            for a in admins
        ]

    def get_platform_admin(self, target_user_id: UUID) -> dict[str, Any] | None:
        user = get_user_by_id(target_user_id)
        if user is None or not bool(user.get("is_platform_admin", False)):
            return None
        return {
            "user_id": str(user["id"]),
            "email": str(user["email"]),
            "full_name": str(user["full_name"]),
        }

    def list_platform_messages(
        self,
        *,
        room_key: str,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * page_size
        with control_read_session() as conn:
            db = orm_session(conn)
            total = int(
                db.scalar(
                    select(func.count())
                    .select_from(PlatformMessageModel)
                    .where(PlatformMessageModel.room_key == room_key)
                )
                or 0
            )
            rows = db.scalars(
                select(PlatformMessageModel)
                .where(PlatformMessageModel.room_key == room_key)
                .order_by(PlatformMessageModel.created_at.desc(), PlatformMessageModel.id.desc())
                .limit(page_size)
                .offset(offset)
            ).all()
            sender_ids = [r.sender_user_id for r in rows if not r.sender_name]
            users_map = get_users_by_ids(sender_ids, conn=conn) if sender_ids else {}
            return [_serialize_platform_message(r, users_map) for r in rows], total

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
                orm_session(conn)
                .scalars(
                    insert(PlatformMessageModel)
                    .values(
                        id=msg_id,
                        room_key=room_key,
                        sender_user_id=principal.user_id,
                        sender_email=principal.email,
                        sender_name=principal.full_name,
                        recipient_user_id=recipient_user_id,
                        body=body,
                    )
                    .returning(PlatformMessageModel)
                )
                .one()
            )
            return _serialize_platform_message(row)

    @staticmethod
    def _build_ticket_conditions(
        *,
        company_id: UUID | None = None,
        status: str | None = None,
        priority: str | None = None,
        company_slug: str | None = None,
        assignee_user_id: UUID | None = None,
        q: str | None = None,
    ) -> list[Any]:
        conditions: list[Any] = []
        if company_id is not None:
            conditions.append(SupportTicketModel.company_id == company_id)
        if status:
            conditions.append(SupportTicketModel.status == status)
        if priority:
            conditions.append(SupportTicketModel.priority == priority)
        clean_slug = company_slug.strip().lower() if company_slug else ""
        if clean_slug:
            conditions.append(func.lower(SupportTicketModel.company_slug) == clean_slug)
        if assignee_user_id is not None:
            conditions.append(SupportTicketModel.assignee_user_id == assignee_user_id)
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            conditions.append(
                or_(
                    SupportTicketModel.ticket_number.ilike(pattern),
                    SupportTicketModel.subject.ilike(pattern),
                    SupportTicketModel.description.ilike(pattern),
                    SupportTicketModel.company_name.ilike(pattern),
                    SupportTicketModel.company_slug.ilike(pattern),
                    SupportTicketModel.created_by_email.ilike(pattern),
                )
            )
        return conditions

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
        conditions = self._build_ticket_conditions(
            status=status,
            priority=priority,
            company_slug=company_slug,
            q=q,
        )
        offset = (page - 1) * page_size
        with control_read_session() as conn:
            db = orm_session(conn)
            total = int(
                db.scalar(select(func.count()).select_from(SupportTicketModel).where(*conditions))
                or 0
            )
            rows = db.scalars(
                select(SupportTicketModel)
                .where(*conditions)
                .order_by(
                    SupportTicketModel.updated_at.desc(),
                    SupportTicketModel.created_at.desc(),
                    SupportTicketModel.id.desc(),
                )
                .limit(page_size)
                .offset(offset)
            ).all()
            assignee_ids = [r.assignee_user_id for r in rows if r.assignee_user_id is not None]
            users_map = get_users_by_ids(assignee_ids, conn=conn) if assignee_ids else {}
            return [_serialize_ticket(r, users_map) for r in rows], total

    def list_company_tickets(
        self,
        company_id: UUID,
        *,
        status: str | None = None,
        priority: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions = self._build_ticket_conditions(
            company_id=company_id,
            status=status,
            priority=priority,
        )
        offset = (page - 1) * page_size
        with control_read_session() as conn:
            db = orm_session(conn)
            total = int(
                db.scalar(select(func.count()).select_from(SupportTicketModel).where(*conditions))
                or 0
            )
            rows = db.scalars(
                select(SupportTicketModel)
                .where(*conditions)
                .order_by(
                    SupportTicketModel.updated_at.desc(),
                    SupportTicketModel.created_at.desc(),
                    SupportTicketModel.id.desc(),
                )
                .limit(page_size)
                .offset(offset)
            ).all()
            assignee_ids = [r.assignee_user_id for r in rows if r.assignee_user_id is not None]
            users_map = get_users_by_ids(assignee_ids, conn=conn) if assignee_ids else {}
            return [_serialize_ticket(r, users_map) for r in rows], total

    def get_kanban_board(
        self,
        *,
        current_user_id: UUID,
        priority: str | None = None,
        company_slug: str | None = None,
        assignee_user_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        conditions = self._build_ticket_conditions(
            priority=priority,
            company_slug=company_slug,
            assignee_user_id=assignee_user_id,
            q=q,
        )
        with control_read_session() as conn:
            db = orm_session(conn)
            rows = db.scalars(
                select(SupportTicketModel)
                .where(*conditions)
                .order_by(
                    SupportTicketModel.updated_at.desc(),
                    SupportTicketModel.created_at.desc(),
                    SupportTicketModel.id.desc(),
                )
                .limit(500)
            ).all()
            assignee_ids = [r.assignee_user_id for r in rows if r.assignee_user_id is not None]
            users_map = get_users_by_ids(assignee_ids, conn=conn) if assignee_ids else {}
            tickets = [_serialize_ticket(r, users_map) for r in rows]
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

    def get_ticket_detail(
        self, ticket_id: UUID, *, company_id: UUID | None = None
    ) -> dict[str, Any]:
        with control_read_session() as conn:
            db = orm_session(conn)
            stmt = select(SupportTicketModel).where(SupportTicketModel.id == ticket_id)
            if company_id is not None:
                stmt = stmt.where(SupportTicketModel.company_id == company_id)
            ticket_row = db.scalar(stmt)
            if ticket_row is None:
                raise NotFoundError(f"Support ticket '{ticket_id}' not found")
            msg_rows = db.scalars(
                select(SupportTicketMessageModel)
                .where(SupportTicketMessageModel.ticket_id == ticket_id)
                .order_by(
                    SupportTicketMessageModel.created_at.asc(),
                    SupportTicketMessageModel.id.asc(),
                )
            ).all()
            user_ids: list[UUID] = []
            if ticket_row.assignee_user_id is not None:
                user_ids.append(ticket_row.assignee_user_id)
            user_ids.extend(m.sender_user_id for m in msg_rows if not m.sender_name)
            users_map = get_users_by_ids(user_ids, conn=conn) if user_ids else {}
            return {
                "ticket": _serialize_ticket(ticket_row, users_map),
                "messages": [_serialize_ticket_message(r, users_map) for r in msg_rows],
            }

    def create_company_ticket(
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
            db = orm_session(conn)
            row = db.scalars(
                insert(SupportTicketModel)
                .values(
                    id=ticket_id,
                    ticket_number=ticket_number,
                    company_id=ctx.company_id,
                    company_slug=ctx.slug,
                    company_name=ctx.name,
                    created_by_user_id=principal.user_id,
                    created_by_email=principal.email,
                    subject=subject,
                    description=description,
                    category=category,
                    priority=priority,
                    module_code=module_code,
                    status=SupportTicketStatus.NEW.value,
                )
                .returning(SupportTicketModel)
            ).one()
            if description:
                db.execute(
                    insert(SupportTicketMessageModel).values(
                        id=uuid4(),
                        ticket_id=ticket_id,
                        sender_realm="tenant",
                        sender_user_id=principal.user_id,
                        sender_email=principal.email,
                        sender_name=principal.full_name,
                        body=description,
                    )
                )
            return _serialize_ticket(row)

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
            db = orm_session(conn)
            existing = db.scalar(
                select(SupportTicketModel).where(SupportTicketModel.id == ticket_id)
            )
            if existing is None:
                raise NotFoundError(f"Support ticket '{ticket_id}' not found")

            current_version = int(existing.version_lock)
            if expected_version_lock is not None and current_version != int(expected_version_lock):
                raise ConflictError(
                    f"Stale ticket version: expected v{expected_version_lock}, "
                    f"current v{current_version} — reload and retry"
                )

            updates: dict[str, Any] = {}
            if status is not None:
                updates["status"] = status
            if priority is not None:
                updates["priority"] = priority
            if assignee_provided:
                if assignee_user_id is None:
                    updates["assignee_user_id"] = None
                    updates["assignee_email"] = None
                    updates["assignee_name"] = None
                else:
                    updates["assignee_user_id"] = assignee_user_id
                    updates["assignee_email"] = assignee_email
                    updates["assignee_name"] = assignee_name
            if resolution_summary is not None:
                updates["resolution_summary"] = resolution_summary

            if not updates:
                return _serialize_ticket(existing)

            updates["version_lock"] = SupportTicketModel.version_lock + 1
            updates["updated_at"] = func.now()

            stmt = update(SupportTicketModel).where(SupportTicketModel.id == ticket_id)
            if expected_version_lock is not None:
                stmt = stmt.where(SupportTicketModel.version_lock == int(expected_version_lock))
            updated = db.scalar(stmt.values(**updates).returning(SupportTicketModel))
            if updated is None:
                raise ConflictError("Concurrent ticket update detected — reload and retry")
            return _serialize_ticket(updated)

    def append_ticket_message(
        self,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
        sender_realm: str = "platform",
        company_id: UUID | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if sender_realm != "platform" and company_id is None:
            raise ValidationError("company_id is required for non-platform ticket messages")
        msg_id = uuid4()
        with control_session() as conn:
            db = orm_session(conn)
            stmt = select(SupportTicketModel).where(SupportTicketModel.id == ticket_id)
            if company_id is not None:
                stmt = stmt.where(SupportTicketModel.company_id == company_id)
            ticket_row = db.scalar(stmt)
            if ticket_row is None:
                raise NotFoundError(f"Support ticket '{ticket_id}' not found")

            msg_row = db.scalars(
                insert(SupportTicketMessageModel)
                .values(
                    id=msg_id,
                    ticket_id=ticket_id,
                    sender_realm=sender_realm,
                    sender_user_id=principal.user_id,
                    sender_email=principal.email,
                    sender_name=principal.full_name,
                    body=body,
                )
                .returning(SupportTicketMessageModel)
            ).one()
            updated_ticket = db.scalars(
                update(SupportTicketModel)
                .where(SupportTicketModel.id == ticket_id)
                .values(updated_at=func.now())
                .returning(SupportTicketModel)
            ).one()
            return _serialize_ticket(updated_ticket), _serialize_ticket_message(msg_row)

    def append_platform_ticket_message(
        self,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.append_ticket_message(
            ticket_id,
            principal=principal,
            body=body,
            sender_realm="platform",
            company_id=None,
        )

    def count_open_tickets(self, *, company_id: UUID | None = None) -> int:
        open_statuses = (
            SupportTicketStatus.NEW.value,
            SupportTicketStatus.TRIAGING.value,
            SupportTicketStatus.INVESTIGATING.value,
            SupportTicketStatus.WAITING_TENANT.value,
        )
        with control_read_session() as conn:
            stmt = (
                select(func.count())
                .select_from(SupportTicketModel)
                .where(SupportTicketModel.status.in_(open_statuses))
            )
            if company_id is not None:
                stmt = stmt.where(SupportTicketModel.company_id == company_id)
            return int(orm_session(conn).scalar(stmt) or 0)
