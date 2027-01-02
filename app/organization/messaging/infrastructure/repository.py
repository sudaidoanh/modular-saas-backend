from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, func, insert, select

from app.organization.identity.public import (
    get_active_company_member,
    list_active_company_members,
)
from app.organization.messaging.infrastructure.models import TenantMessageModel
from app.platform.support.public import (
    append_ticket_message,
    create_company_ticket,
    get_company_ticket_detail,
    list_company_tickets,
)
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)


def _serialize_tenant_message(model: TenantMessageModel) -> dict[str, Any]:
    return {
        "id": str(model.id),
        "room_key": str(model.room_key),
        "sender_user_id": str(model.sender_user_id),
        "sender_email": str(model.sender_email),
        "sender_name": str(model.sender_name or ""),
        "recipient_user_id": (
            str(model.recipient_user_id) if model.recipient_user_id is not None else None
        ),
        "body": str(model.body),
        "created_at": model.created_at.isoformat() if model.created_at else None,
    }


class SqlAlchemyTenantMessagingRepository:
    def count_messages(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> int:
            return int(
                orm_session(active_conn).scalar(
                    select(func.count()).select_from(TenantMessageModel)
                )
                or 0
            )

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def list_contacts(self, ctx: CompanyContext, *, current_user_id: UUID) -> list[dict[str, Any]]:
        members = list_active_company_members(ctx.company_id, exclude_temp_maintenance=False)
        return [
            {
                "user_id": str(m["user_id"]),
                "email": str(m["email"]),
                "full_name": str(m["full_name"]),
                "role": str(m["role"]),
                "is_temp_maintenance": bool(m["is_temp_maintenance"]),
                "is_self": UUID(str(m["user_id"])) == current_user_id,
            }
            for m in members
        ]

    def get_active_member(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any] | None:
        member = get_active_company_member(
            ctx.company_id, target_user_id, exclude_temp_maintenance=False
        )
        if member is None:
            return None
        return {
            "user_id": str(member["user_id"]),
            "email": str(member["email"]),
            "full_name": str(member["full_name"]),
            "role": str(member["role"]),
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
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total = int(
                db.scalar(
                    select(func.count())
                    .select_from(TenantMessageModel)
                    .where(TenantMessageModel.room_key == room_key)
                )
                or 0
            )
            models = db.scalars(
                select(TenantMessageModel)
                .where(TenantMessageModel.room_key == room_key)
                .order_by(TenantMessageModel.created_at.desc(), TenantMessageModel.id.desc())
                .limit(page_size)
                .offset(offset)
            ).all()
        return [_serialize_tenant_message(m) for m in models], total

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
            model = (
                orm_session(conn)
                .scalars(
                    insert(TenantMessageModel)
                    .values(
                        id=msg_id,
                        company_id=ctx.company_id,
                        room_key=room_key,
                        sender_user_id=principal.user_id,
                        sender_email=principal.email,
                        sender_name=principal.full_name,
                        recipient_user_id=recipient_user_id,
                        body=body,
                    )
                    .returning(TenantMessageModel)
                )
                .one()
            )
        return _serialize_tenant_message(model)

    def list_support_tickets(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        priority: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return list_company_tickets(
            ctx.company_id,
            status=status,
            priority=priority,
            page=page,
            page_size=page_size,
        )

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
        return create_company_ticket(
            ctx,
            principal=principal,
            subject=subject,
            description=description,
            category=category,
            priority=priority,
            module_code=module_code,
        )

    def get_support_ticket_detail(self, ctx: CompanyContext, ticket_id: UUID) -> dict[str, Any]:
        return get_company_ticket_detail(ctx.company_id, ticket_id)

    def append_tenant_ticket_message(
        self,
        ctx: CompanyContext,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        return append_ticket_message(
            ticket_id,
            principal=principal,
            body=body,
            sender_realm="tenant",
            company_id=ctx.company_id,
        )
