from __future__ import annotations

from app.platform.plans.domain.ports import PlanRepositoryPort
from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository

__all__ = [
    "get_plan_repository_port",
]


def get_plan_repository_port() -> PlanRepositoryPort:
    return SqlAlchemyPlanRepository()
