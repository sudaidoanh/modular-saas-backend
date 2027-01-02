from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.constants import DEFAULT_TECH_TTL_DAYS
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class MaintenanceRepositoryPort(Protocol):
    def list_technicians(self, ctx: CompanyContext) -> list[dict[str, Any]]: ...

    def create_technician(
        self,
        ctx: CompanyContext,
        *,
        email: str,
        full_name: str,
        password: str,
        ttl_days: int = DEFAULT_TECH_TTL_DAYS,
        notes: str = "",
    ) -> dict[str, Any]: ...

    def update_technician_expiry(
        self, ctx: CompanyContext, target_user_id: UUID, ttl_days: int
    ) -> dict[str, Any]: ...

    def revoke_technician(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any]: ...

    def count_pending_requests(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...

    def list_requests(
        self,
        ctx: CompanyContext,
        *,
        technician_user_id: UUID | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def create_access_request(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        module_code: str,
        reason: str,
        requested_duration_hours: int = 24,
    ) -> dict[str, Any]: ...

    def review_access_request(
        self,
        ctx: CompanyContext,
        request_id: UUID,
        *,
        approve: bool,
        reviewer_email: str,
        duration_hours: int | None = None,
        review_note: str = "",
    ) -> dict[str, Any]: ...

    def revoke_access_request(
        self,
        ctx: CompanyContext,
        request_id: UUID,
        *,
        reviewer_email: str,
        review_note: str = "",
    ) -> dict[str, Any]: ...

    def has_active_grant(
        self,
        ctx: CompanyContext,
        technician_user_id: UUID,
        module_code: str,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def read_module_trace_data(
        self, ctx: CompanyContext, module_code: str, limit: int = 50
    ) -> dict[str, Any]: ...

    def read_module_trace_logs(
        self,
        ctx: CompanyContext,
        module_code: str,
        limit: int = 50,
        request_id: str | None = None,
    ) -> dict[str, Any]: ...
