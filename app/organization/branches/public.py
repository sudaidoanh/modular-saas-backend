from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
from app.shared_kernel.domain.value_objects import CompanyContext


def get_branch_by_id(
    ctx: CompanyContext,
    branch_id: UUID,
    *,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return SqlAlchemyBranchRepository().get_branch_by_id(ctx, branch_id, conn=conn)


def get_branches_by_ids(
    ctx: CompanyContext,
    branch_ids: Sequence[UUID],
    *,
    conn: Connection | None = None,
) -> dict[UUID, dict[str, Any]]:
    return SqlAlchemyBranchRepository().get_branches_by_ids(ctx, branch_ids, conn=conn)


def search_branch_ids(
    ctx: CompanyContext,
    *,
    q: str,
    conn: Connection | None = None,
) -> list[UUID]:
    return SqlAlchemyBranchRepository().search_branch_ids(ctx, q=q, conn=conn)


def get_default_branch(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return SqlAlchemyBranchRepository().get_default_branch(ctx, conn=conn)


def ensure_default_branch(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> dict[str, Any]:
    return SqlAlchemyBranchRepository().ensure_default_branch(ctx, conn=conn)


def list_branches(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyBranchRepository().list_branches(ctx, conn=conn)


def list_active_branches(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyBranchRepository().list_active_branches(ctx, conn=conn)


def count_branches(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyBranchRepository().count_branches(ctx, conn=conn)
