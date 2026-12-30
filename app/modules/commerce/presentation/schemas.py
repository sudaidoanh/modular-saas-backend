from __future__ import annotations

from pydantic import BaseModel, Field


class CategoryCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    slug: str = Field(..., min_length=2, max_length=80)
    description: str = ""
    icon: str = "tag"
    sort_order: int = 0
    is_visible: bool = True
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)


class CategoryUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=80)
    description: str | None = None
    sort_order: int | None = None
    is_visible: bool | None = None
    translations: dict[str, dict[str, str]] | None = None
    version_lock: int | None = Field(default=None, ge=1)


class ProductCreateRequest(BaseModel):
    sku: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=2, max_length=160)
    description: str = ""
    branch_id: str | None = None
    category_id: str | None = None
    price_cents: int = Field(..., ge=0)
    stock_qty: int = Field(default=10, ge=0)
    image_url: str | None = None
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)


class ProductUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = None
    branch_id: str | None = None
    category_id: str | None = None
    price_cents: int | None = Field(default=None, ge=0)
    stock_qty: int | None = Field(default=None, ge=0)
    image_url: str | None = None
    is_active: bool | None = None
    translations: dict[str, dict[str, str]] | None = None
    version_lock: int | None = Field(default=None, ge=1)


class OrderItemInput(BaseModel):
    product_id: str
    quantity: int = Field(..., ge=1)


class OrderCreateRequest(BaseModel):
    branch_id: str | None = None
    customer_name: str = Field(..., min_length=2, max_length=120)
    customer_email: str = Field(..., min_length=4, max_length=160)
    items: list[OrderItemInput]


class OrderStatusUpdateRequest(BaseModel):
    status: str
    notes: str | None = None
    version_lock: int | None = Field(default=None, ge=1)


class OrderRefundRequest(BaseModel):
    amount_cents: int = Field(..., gt=0)
    reason: str = Field(..., min_length=3, max_length=240)
    restock_items: bool = False
