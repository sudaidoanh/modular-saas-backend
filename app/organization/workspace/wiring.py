from __future__ import annotations

from app.organization.workspace.application.service import WorkspaceApplicationService
from app.organization.workspace.domain.ports import WorkspaceRepositoryPort
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.ports import AppSettingsPort, CacheServicePort
from app.shared_kernel.wiring import get_app_settings_port, get_cache_service_port

__all__ = [
    "build_workspace_service",
    "get_workspace_cache_port",
    "get_workspace_repository_port",
]


def get_workspace_repository_port() -> WorkspaceRepositoryPort:
    return SqlAlchemyWorkspaceRepository()


def get_workspace_cache_port() -> CacheServicePort:
    return get_cache_service_port()


def build_workspace_service(
    workspaces: WorkspaceRepositoryPort | None = None,
    *,
    cache: CacheServicePort | None = None,
    settings: AppSettingsPort | None = None,
) -> WorkspaceApplicationService:
    return WorkspaceApplicationService(
        workspaces=workspaces if workspaces is not None else get_workspace_repository_port(),
        cache=cache if cache is not None else get_cache_service_port(),
        settings=settings if settings is not None else get_app_settings_port(),
    )
