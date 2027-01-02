from __future__ import annotations

from typing import Any, Protocol

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class CustomerPortalRepositoryPort(Protocol):
    def store_otp_challenge(
        self,
        ctx: CompanyContext,
        norm_email: str,
        code_hash: str,
    ) -> None: ...

    def consume_otp_challenge(
        self,
        ctx: CompanyContext,
        norm_email: str,
        code_hash: str,
        *,
        max_failed_attempts: int = 5,
    ) -> bool: ...

    def count_active_otp_challenges(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...

    def list_orders(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]: ...

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def list_lookups(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]: ...

    def list_lookups_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...
