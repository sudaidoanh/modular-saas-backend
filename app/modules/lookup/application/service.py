from __future__ import annotations

from typing import Any
from uuid import UUID

from app.modules.lookup.domain.ports import LookupRepositoryPort
from app.modules.lookup.domain.rules import validate_lookup_record_payload
from app.shared_kernel.domain.rules import apply_localized_fields, resolve_locale
from app.shared_kernel.domain.value_objects import CompanyContext

_LOOKUP_LOCALIZED_FIELDS: tuple[str, ...] = ("subject_name", "summary", "description")


class LookupApplicationService:
    def __init__(self, lookup: LookupRepositoryPort) -> None:
        self._lookup = lookup

    def list_public_previews(
        self,
        ctx: CompanyContext,
        *,
        lang: str | None = None,
        accept_language: str | None = None,
    ) -> list[dict[str, Any]]:
        resolved = resolve_locale(lang, accept_language)
        return [
            apply_localized_fields(item, resolved, _LOOKUP_LOCALIZED_FIELDS)
            for item in self._lookup.list_public_previews(ctx)
        ]

    def list_public_previews_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 20,
        lang: str | None = None,
        accept_language: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        items, total = self._lookup.list_public_previews_paginated(
            ctx,
            q=q,
            category=category,
            page=page,
            page_size=page_size,
        )
        resolved = resolve_locale(lang, accept_language)
        localized = [
            apply_localized_fields(item, resolved, _LOOKUP_LOCALIZED_FIELDS) for item in items
        ]
        return localized, total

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

    def list_admin_records_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._lookup.list_admin_records_paginated(
            ctx,
            q=q,
            category=category,
            page=page,
            page_size=page_size,
        )

    def get_admin_record(self, ctx: CompanyContext, record_id: UUID) -> dict[str, Any]:
        return self._lookup.get_admin_record(ctx, record_id)

    def create_record(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        validated = validate_lookup_record_payload(data, partial=False)
        return self._lookup.create_record(ctx, validated)

    def update_record(
        self, ctx: CompanyContext, record_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        validated = validate_lookup_record_payload(data, partial=True)
        return self._lookup.update_record(ctx, record_id, validated)

    def delete_record(self, ctx: CompanyContext, record_id: UUID) -> None:
        self._lookup.delete_record(ctx, record_id)
