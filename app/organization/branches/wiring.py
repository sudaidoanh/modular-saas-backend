from __future__ import annotations

from app.organization.branches.application.service import BranchApplicationService
from app.organization.branches.domain.ports import BranchRepositoryPort
from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository

__all__ = [
    "build_branch_service",
    "get_branch_repository_port",
]


def get_branch_repository_port() -> BranchRepositoryPort:
    return SqlAlchemyBranchRepository()


def build_branch_service(
    branches: BranchRepositoryPort | None = None,
) -> BranchApplicationService:
    return BranchApplicationService(
        branches=branches if branches is not None else get_branch_repository_port(),
    )
