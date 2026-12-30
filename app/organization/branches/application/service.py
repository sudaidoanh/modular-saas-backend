from __future__ import annotations

from typing import Any
from uuid import UUID

from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
from app.shared_kernel.domain.value_objects import CompanyContext


class BranchApplicationService:
    def __init__(self, branches: SqlAlchemyBranchRepository | None = None) -> None:
        self._branches = branches or SqlAlchemyBranchRepository()

    def list_branches(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return self._branches.list_branches(ctx)

    def get_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        return self._branches.get_branch(ctx, branch_id)

    def create_branch(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        return self._branches.create_branch(ctx, data)

    def update_branch(
        self, ctx: CompanyContext, branch_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        return self._branches.update_branch(ctx, branch_id, data)

    def archive_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        return self._branches.archive_branch(ctx, branch_id)
