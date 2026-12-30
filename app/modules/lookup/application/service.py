from __future__ import annotations

from typing import Any
from uuid import UUID

from app.modules.lookup.infrastructure.repository import SqlAlchemyLookupRepository
from app.shared_kernel.domain.value_objects import CompanyContext


class LookupApplicationService:
    def __init__(self, lookup: SqlAlchemyLookupRepository | None = None) -> None:
        self._lookup = lookup or SqlAlchemyLookupRepository()

    def list_public_previews(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return self._lookup.list_public_previews(ctx)

    def create_paid_lookup_order(
        self,
        ctx: CompanyContext,
        *,
        record_code: str,
        requester_email: str,
    ) -> dict[str, Any]:
        return self._lookup.create_paid_lookup_order(ctx, record_code, requester_email)

    def list_admin_records(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return self._lookup.list_admin_records(ctx)

    def get_admin_record(self, ctx: CompanyContext, record_id: UUID) -> dict[str, Any]:
        return self._lookup.get_admin_record(ctx, record_id)

    def create_record(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        return self._lookup.create_record(ctx, data)

    def update_record(
        self, ctx: CompanyContext, record_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        return self._lookup.update_record(ctx, record_id, data)

    def delete_record(self, ctx: CompanyContext, record_id: UUID) -> None:
        self._lookup.delete_record(ctx, record_id)
