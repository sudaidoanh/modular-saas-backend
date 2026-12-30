from __future__ import annotations

from fastapi import APIRouter

from app.modules.commerce.presentation.catalog_router import router as catalog_router
from app.modules.commerce.presentation.orders_router import router as orders_router
from app.modules.commerce.presentation.public_catalog_router import (
    router as public_catalog_router,
)

router = APIRouter(tags=["commerce"])
router.include_router(public_catalog_router)
router.include_router(catalog_router)
router.include_router(orders_router)
