from __future__ import annotations

from pydantic import BaseModel, Field


class InventoryUpsertRequest(BaseModel):
    branch_id: str
    product_id: str
    stock_qty: int = Field(..., ge=0)


class StockTransferRequest(BaseModel):
    product_id: str
    from_branch_id: str
    to_branch_id: str
    quantity: int = Field(..., gt=0)
    notes: str = Field(default="", max_length=240)
