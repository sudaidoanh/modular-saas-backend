from __future__ import annotations

from typing import Any
from uuid import UUID

from app.organization.branches.domain.ports import BranchRepositoryPort
from app.organization.branches.domain.rules import assert_branch_quota_available
from app.shared_kernel.domain.value_objects import CompanyContext


class BranchApplicationService:
    def __init__(self, branches: BranchRepositoryPort) -> None:
        self._branches = branches

    def list_branches(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return self._branches.list_branches(ctx)

    def list_branches_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._branches.list_branches_paginated(
            ctx,
            q=q,
            status=status,
            page=page,
            page_size=page_size,
        )

    def get_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        return self._branches.get_branch(ctx, branch_id)

    def create_branch(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        active_count = self._branches.count_active_branches(ctx)
        assert_branch_quota_available(active_count, ctx.max_branches, plan_code=ctx.plan_code)
        return self._branches.create_branch(ctx, data)

    def update_branch(
        self, ctx: CompanyContext, branch_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        if data.get("is_active") is True:
            existing = self._branches.get_branch(ctx, branch_id)
            if not bool(existing.get("is_active", False)):
                active_count = self._branches.count_active_branches(ctx)
                assert_branch_quota_available(
                    active_count, ctx.max_branches, plan_code=ctx.plan_code
                )
        return self._branches.update_branch(ctx, branch_id, data)

    def archive_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        return self._branches.archive_branch(ctx, branch_id)
