from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.organization.isolation.application.service import IsolationApplicationService
from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

logger = logging.getLogger(__name__)

router = APIRouter(tags=["isolation_and_health"])


@router.get("/api/health")
def health(cloud: CloudServices = Depends(get_cloud_services)) -> dict[str, Any]:
    return IsolationApplicationService().get_health(cloud.provider)


@router.get("/api/health/live")
def liveness() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/api/health/ready")
def readiness() -> dict[str, Any]:
    svc = IsolationApplicationService()
    try:
        if svc.check_readiness():
            pools = svc.get_pool_metrics()
            return {
                "status": "ready",
                "database": "ok",
                "db_replica_configured": bool(
                    pools["app_read"]["replica_enabled"] or pools["owner_read"]["replica_enabled"]
                ),
                "db_pools": pools,
                "redis": svc.get_redis_status(),
            }
    except Exception as exc:
        logger.warning("Database readiness check failed", exc_info=True)
        raise HTTPException(status_code=503, detail="DB not ready") from exc
    raise HTTPException(status_code=503, detail="DB not ready")


@router.get("/api/admin/dashboard")
def admin_dashboard(
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
    cloud: CloudServices = Depends(get_cloud_services),
) -> dict[str, Any]:
    try:
        return IsolationApplicationService().get_admin_dashboard(ctx, principal, cloud)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/isolation-proof")
def isolation_proof(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> dict[str, Any]:
    try:
        return IsolationApplicationService().get_isolation_proof(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)
