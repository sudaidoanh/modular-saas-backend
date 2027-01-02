from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class BranchRepositoryPort(Protocol):
    def get_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]: ...

    def get_branch_by_id(
        self,
        ctx: CompanyContext,
        branch_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def get_branches_by_ids(
        self,
        ctx: CompanyContext,
        branch_ids: Sequence[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]: ...

    def search_branch_ids(
        self,
        ctx: CompanyContext,
        *,
        q: str,
        conn: TransactionHandle | None = None,
    ) -> list[UUID]: ...

    def list_branches(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_active_branches(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def count_branches(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...

    def count_active_branches(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...

    def list_branches_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def create_branch(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]: ...

    def update_branch(
        self, ctx: CompanyContext, branch_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]: ...

    def archive_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]: ...

    def get_default_branch(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def ensure_default_branch(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def get_default_branch_id(self, ctx: CompanyContext) -> UUID: ...
