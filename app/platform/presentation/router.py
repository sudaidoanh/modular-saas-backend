from __future__ import annotations

from fastapi import APIRouter

from app.platform.presentation.company_billing_router import router as company_billing_router
from app.platform.presentation.payments_router import router as payments_router
from app.platform.presentation.platform_admin_router import router as platform_admin_router

router = APIRouter(tags=["platform"])
router.include_router(platform_admin_router)
router.include_router(company_billing_router)
router.include_router(payments_router)
