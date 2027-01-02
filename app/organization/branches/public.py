from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.organization.branches.domain.ports import BranchRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _branch_repo() -> BranchRepositoryPort:
    from app.organization.branches.wiring import get_branch_repository_port

    return get_branch_repository_port()


def get_branch_by_id(
    ctx: CompanyContext,
    branch_id: UUID,
    *,
    conn: TransactionHandle | None = None,
) -> dict[str, Any] | None:
    return _branch_repo().get_branch_by_id(ctx, branch_id, conn=conn)


def get_branches_by_ids(
    ctx: CompanyContext,
    branch_ids: Sequence[UUID],
    *,
    conn: TransactionHandle | None = None,
) -> dict[UUID, dict[str, Any]]:
    return _branch_repo().get_branches_by_ids(ctx, branch_ids, conn=conn)


def search_branch_ids(
    ctx: CompanyContext,
    *,
    q: str,
    conn: TransactionHandle | None = None,
) -> list[UUID]:
    return _branch_repo().search_branch_ids(ctx, q=q, conn=conn)


def get_default_branch(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> dict[str, Any] | None:
    return _branch_repo().get_default_branch(ctx, conn=conn)


def ensure_default_branch(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _branch_repo().ensure_default_branch(ctx, conn=conn)


def list_branches(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _branch_repo().list_branches(ctx, conn=conn)


def list_active_branches(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _branch_repo().list_active_branches(ctx, conn=conn)


def count_branches(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _branch_repo().count_branches(ctx, conn=conn)
