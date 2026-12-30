from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.bootstrap.seed import bootstrap_and_seed
from app.modules.accounting.presentation.router import router as accounting_router
from app.modules.async_jobs.presentation.router import router as async_jobs_router
from app.modules.blog.presentation.router import router as blog_router
from app.modules.commerce.presentation.router import router as commerce_router
from app.modules.hrm.presentation.router import router as hrm_router
from app.modules.inventory.presentation.router import router as inventory_router
from app.modules.lookup.presentation.router import router as lookup_router
from app.organization.audit.presentation.router import router as audit_router
from app.organization.branches.presentation.router import router as branches_router
from app.organization.customer_portal.presentation.router import router as customer_portal_router
from app.organization.identity.presentation.router import router as identity_router
from app.organization.isolation.presentation.router import router as isolation_router
from app.organization.workspace.presentation.router import router as workspace_router
from app.platform.presentation.router import router as platform_router


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    bootstrap_and_seed()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="Modular Enterprise SaaS Backend",
        version="0.1.0",
        description=(
            "Modular Multi-Tenant Enterprise Platform — Platform Plans & 1% Monthly Billing, "
            "Companies & Branches (Schema + FORCE RLS), Composable Commerce, Double-Entry "
            "Accounting, HRM, Paid Lookup, Blog CMS & Dual-Cloud Floci."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^http://([a-z0-9-]+\.)?localhost(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Total-Count", "Idempotency-Replayed"],
    )

    for router in (
        isolation_router,
        audit_router,
        identity_router,
        customer_portal_router,
        platform_router,
        branches_router,
        workspace_router,
        commerce_router,
        inventory_router,
        accounting_router,
        hrm_router,
        lookup_router,
        blog_router,
        async_jobs_router,
    ):
        app.include_router(router)

    return app
