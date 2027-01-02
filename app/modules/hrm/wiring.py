from __future__ import annotations

from app.modules.hrm.application.service import HrmApplicationService
from app.modules.hrm.domain.ports import HrmRepositoryPort
from app.modules.hrm.infrastructure.repository import SqlAlchemyHrmRepository

__all__ = [
    "build_hrm_service",
    "get_hrm_repository_port",
]


def get_hrm_repository_port() -> HrmRepositoryPort:
    return SqlAlchemyHrmRepository()


def build_hrm_service(
    hrm: HrmRepositoryPort | None = None,
) -> HrmApplicationService:
    return HrmApplicationService(hrm=hrm if hrm is not None else get_hrm_repository_port())
