from __future__ import annotations

from collections.abc import Iterable
from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import ColumnElement

from app.modules.commerce.infrastructure.models import CategoryModel, ProductModel
from app.modules.inventory import public as inventory_public
from app.organization.branches import public as branches_public
from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import (
    CATEGORY_TRANSLATION_FIELDS,
    PRODUCT_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.cache.cache_service import (
    cache_service,
    invalidate_after_commit,
)
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


class SqlAlchemyCatalogRepository:
    @staticmethod
    def _serialize_category(model: CategoryModel) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "name": str(model.name),
            "slug": str(model.slug),
            "description": str(model.description or ""),
            "icon": str(model.icon),
            "sort_order": int(model.sort_order),
            "is_visible": bool(model.is_visible),
            "translations": parse_translations_json(model.translations_json),
            "version_lock": int(model.version_lock),
        }

    @staticmethod
    def _serialize_product(
        model: ProductModel,
        *,
        branch_name: str | None,
        category_name: str | None,
        category_slug: str | None,
        include_created_at: bool = False,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": str(model.id),
            "branch_id": str(model.branch_id) if model.branch_id else None,
            "branch_name": branch_name,
            "category_id": str(model.category_id) if model.category_id else None,
            "category_name": category_name,
            "category_slug": category_slug,
            "sku": str(model.sku),
            "name": str(model.name),
            "description": str(model.description or ""),
            "price_cents": int(model.price_cents),
            "currency": str(model.currency),
            "stock_qty": int(model.stock_qty),
            "image_url": str(model.image_url or ""),
            "is_active": bool(model.is_active),
            "translations": parse_translations_json(model.translations_json),
            "version_lock": int(model.version_lock),
        }
        if include_created_at:
            out["created_at"] = model.created_at.isoformat()
        return out

    @staticmethod
    def _serialize_product_brief(model: ProductModel) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "branch_id": str(model.branch_id) if model.branch_id else None,
            "category_id": str(model.category_id) if model.category_id else None,
            "sku": str(model.sku),
            "name": str(model.name),
            "price_cents": int(model.price_cents),
            "currency": str(model.currency),
            "stock_qty": int(model.stock_qty),
            "is_active": bool(model.is_active),
        }

    def list_categories(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "categories"):
                return []
            models = (
                orm_session(active_conn)
                .scalars(
                    select(CategoryModel).order_by(
                        CategoryModel.sort_order.asc(),
                        CategoryModel.name.asc(),
                    )
                )
                .all()
            )
            return [self._serialize_category(m) for m in models]

    def list_categories_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        is_visible: bool | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[ColumnElement[bool]] = []
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            conditions.append(
                or_(CategoryModel.name.ilike(pattern), CategoryModel.slug.ilike(pattern))
            )
        if is_visible is not None:
            conditions.append(CategoryModel.is_visible.is_(is_visible))

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(CategoryModel).where(*conditions)) or 0
            )
            models = db.scalars(
                select(CategoryModel)
                .where(*conditions)
                .order_by(
                    CategoryModel.sort_order.asc(),
                    CategoryModel.name.asc(),
                    CategoryModel.id.asc(),
                )
                .limit(page_size)
                .offset(offset)
            ).all()
            return [self._serialize_category(m) for m in models], total_count

    def get_category(self, ctx: CompanyContext, category_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            model = orm_session(conn).scalar(
                select(CategoryModel).where(CategoryModel.id == category_id)
            )
            if model is None:
                raise NotFoundError("Category not found")
            return self._serialize_category(model)

    def create_category(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        cid = uuid4()
        normalized_translations = normalize_translations(
            data.get("translations"), CATEGORY_TRANSLATION_FIELDS
        )
        try:
            with company_session(ctx) as conn:
                db = orm_session(conn)
                db.add(
                    CategoryModel(
                        id=cid,
                        company_id=ctx.company_id,
                        name=str(data["name"]).strip(),
                        slug=str(data["slug"]).strip().lower(),
                        description=str(data.get("description", "")),
                        icon=str(data.get("icon", "tag")),
                        sort_order=int(data.get("sort_order", 0)),
                        is_visible=bool(data.get("is_visible", True)),
                        translations_json=normalized_translations,
                    )
                )
                db.flush()
        except IntegrityError as exc:
            raise ConflictError(f"Category slug '{data['slug']}' already exists") from exc
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return {
            **data,
            "id": str(cid),
            "translations": normalized_translations,
            "version_lock": 1,
        }

    def update_category(
        self, ctx: CompanyContext, category_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            with company_session(ctx) as conn:
                db = orm_session(conn)
                existing = db.scalar(select(CategoryModel).where(CategoryModel.id == category_id))
                if existing is None:
                    raise NotFoundError("Category not found")

                values: dict[str, Any] = {}

                if data.get("name") is not None:
                    clean_name = str(data["name"]).strip()
                    if len(clean_name) < 2:
                        raise ValidationError("Category name must be at least 2 characters")
                    values["name"] = clean_name

                if data.get("slug") is not None:
                    clean_slug = str(data["slug"]).strip().lower()
                    if len(clean_slug) < 2:
                        raise ValidationError("Category slug must be at least 2 characters")
                    values["slug"] = clean_slug

                if data.get("description") is not None:
                    values["description"] = str(data["description"])

                if data.get("sort_order") is not None:
                    values["sort_order"] = int(data["sort_order"])

                if data.get("is_visible") is not None:
                    values["is_visible"] = bool(data["is_visible"])

                if "translations" in data and data["translations"] is not None:
                    values["translations_json"] = normalize_translations(
                        data["translations"], CATEGORY_TRANSLATION_FIELDS
                    )

                expected_version = data.get("version_lock")
                if not values:
                    if expected_version is not None and int(existing.version_lock) != int(
                        expected_version
                    ):
                        raise ConflictError(
                            f"Stale record version: expected v{expected_version}, "
                            f"current v{int(existing.version_lock)} — reload and retry"
                        )
                    return self._serialize_category(existing)

                values["version_lock"] = CategoryModel.version_lock + 1
                upd_stmt = update(CategoryModel).where(CategoryModel.id == category_id)
                if expected_version is not None:
                    upd_stmt = upd_stmt.where(CategoryModel.version_lock == int(expected_version))
                updated = db.scalar(
                    upd_stmt.values(**values).returning(CategoryModel),
                    execution_options={"populate_existing": True},
                )
                if updated is None:
                    cur_ver = db.scalar(
                        select(CategoryModel.version_lock).where(CategoryModel.id == category_id)
                    )
                    if cur_ver is not None:
                        raise ConflictError(
                            f"Stale record version: expected v{expected_version}, "
                            f"current v{int(cur_ver)} — reload and retry"
                        )
                    raise NotFoundError("Category not found")
                result = self._serialize_category(updated)
        except IntegrityError as exc:
            raise ConflictError(f"Category slug '{data.get('slug')}' already exists") from exc
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result

    def delete_category(self, ctx: CompanyContext, category_id: UUID) -> None:
        with company_session(ctx) as conn:
            deleted = orm_session(conn).scalar(
                delete(CategoryModel)
                .where(CategoryModel.id == category_id)
                .returning(CategoryModel.id)
            )
            if deleted is None:
                raise NotFoundError("Category not found")
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")

    def _enrich_product_rows(
        self,
        ctx: CompanyContext,
        conn: Connection,
        rows: list[tuple[ProductModel, str | None, str | None]],
        *,
        include_created_at: bool = False,
    ) -> list[dict[str, Any]]:
        branch_ids = [prod.branch_id for prod, _cn, _cs in rows if prod.branch_id is not None]
        branches_by_id = (
            branches_public.get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}
        )
        return [
            self._serialize_product(
                prod,
                branch_name=(
                    str(branches_by_id[prod.branch_id]["name"])
                    if prod.branch_id in branches_by_id
                    else None
                ),
                category_name=cat_name,
                category_slug=cat_slug,
                include_created_at=include_created_at,
            )
            for prod, cat_name, cat_slug in rows
        ]

    def _fetch_product_by_id(
        self, ctx: CompanyContext, conn: Connection, product_id: UUID
    ) -> dict[str, Any]:
        row = (
            orm_session(conn)
            .execute(
                select(ProductModel, CategoryModel.name, CategoryModel.slug)
                .outerjoin(CategoryModel, CategoryModel.id == ProductModel.category_id)
                .where(ProductModel.id == product_id)
            )
            .first()
        )
        if row is None:
            raise NotFoundError("Product not found")
        prod, cat_name, cat_slug = row
        return self._enrich_product_rows(ctx, conn, [(prod, cat_name, cat_slug)])[0]

    def get_product(self, ctx: CompanyContext, product_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            return self._fetch_product_by_id(ctx, conn, product_id)

    def list_products(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        branch_id: str | None = None,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        conditions: list[ColumnElement[bool]] = []
        if category_slug:
            conditions.append(CategoryModel.slug == category_slug)
        if branch_id:
            bid = _parse_uuid(branch_id, "branch_id")
            conditions.append(or_(ProductModel.branch_id == bid, ProductModel.branch_id.is_(None)))

        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products") or not table_exists(
                active_conn, ctx.schema_name, "categories"
            ):
                return []
            rows = (
                orm_session(active_conn)
                .execute(
                    select(ProductModel, CategoryModel.name, CategoryModel.slug)
                    .outerjoin(CategoryModel, CategoryModel.id == ProductModel.category_id)
                    .where(*conditions)
                    .order_by(ProductModel.created_at.desc())
                )
                .all()
            )
            typed_rows: list[tuple[ProductModel, str | None, str | None]] = [
                (r[0], r[1], r[2]) for r in rows
            ]
            return self._enrich_product_rows(ctx, active_conn, typed_rows)

    def list_products_paginated(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        category_id: str | None = None,
        branch_id: str | None = None,
        q: str | None = None,
        active_only: bool = False,
        page: int = 1,
        page_size: int = 50,
        *,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[ColumnElement[bool]] = []
        if active_only:
            conditions.append(ProductModel.is_active.is_(True))
        if category_slug:
            conditions.append(CategoryModel.slug == category_slug.strip().lower())
        if category_id:
            conditions.append(ProductModel.category_id == _parse_uuid(category_id, "category_id"))
        if branch_id:
            bid = _parse_uuid(branch_id, "branch_id")
            conditions.append(or_(ProductModel.branch_id == bid, ProductModel.branch_id.is_(None)))
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            conditions.append(
                or_(ProductModel.name.ilike(pattern), ProductModel.sku.ilike(pattern))
            )

        offset = (page - 1) * page_size
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products") or not table_exists(
                active_conn, ctx.schema_name, "categories"
            ):
                return [], 0
            db = orm_session(active_conn)
            total_count = int(
                db.scalar(
                    select(func.count())
                    .select_from(ProductModel)
                    .outerjoin(CategoryModel, CategoryModel.id == ProductModel.category_id)
                    .where(*conditions)
                )
                or 0
            )
            rows = db.execute(
                select(ProductModel, CategoryModel.name, CategoryModel.slug)
                .outerjoin(CategoryModel, CategoryModel.id == ProductModel.category_id)
                .where(*conditions)
                .order_by(ProductModel.created_at.desc(), ProductModel.id.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            typed_rows: list[tuple[ProductModel, str | None, str | None]] = [
                (r[0], r[1], r[2]) for r in rows
            ]
            return self._enrich_product_rows(ctx, active_conn, typed_rows), total_count

    def get_public_product_by_sku(
        self, ctx: CompanyContext, sku: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with company_read_only_session(ctx) as conn:
            row = (
                orm_session(conn)
                .execute(
                    select(ProductModel, CategoryModel.name, CategoryModel.slug)
                    .outerjoin(CategoryModel, CategoryModel.id == ProductModel.category_id)
                    .where(
                        func.upper(ProductModel.sku) == sku.strip().upper(),
                        ProductModel.is_active.is_(True),
                    )
                )
                .first()
            )
            if row is None:
                raise NotFoundError(f"Product '{sku}' not found")
            prod, cat_name, cat_slug = row
            product = self._enrich_product_rows(
                ctx, conn, [(prod, cat_name, cat_slug)], include_created_at=True
            )[0]
            branch_stock: list[dict[str, Any]] = []
            if ctx.has_module(ModuleKey.INVENTORY):
                branch_stock = inventory_public.list_product_branch_stocks(
                    ctx, product_id=prod.id, conn=conn
                )
            return product, branch_stock

    def list_active_product_skus(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_read_only_session(ctx) as conn:
            rows = (
                orm_session(conn)
                .execute(
                    select(ProductModel.sku, ProductModel.created_at)
                    .where(ProductModel.is_active.is_(True))
                    .order_by(ProductModel.created_at.desc())
                )
                .all()
            )
            return [{"sku": str(r[0]), "updated_at": r[1].isoformat()} for r in rows]

    def get_product_branch_id(self, ctx: CompanyContext, product_id: UUID) -> str | None:
        with company_read_only_session(ctx) as conn:
            row = (
                orm_session(conn)
                .execute(select(ProductModel.branch_id).where(ProductModel.id == product_id))
                .first()
            )
            if row is None:
                raise NotFoundError("Product not found")
            return str(row[0]) if row[0] is not None else None

    def create_product(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        pid = uuid4()
        cat_id = (
            _parse_uuid(str(data["category_id"]), "category_id")
            if data.get("category_id")
            else None
        )
        branch_id = (
            _parse_uuid(str(data["branch_id"]), "branch_id") if data.get("branch_id") else None
        )
        stock_qty = int(data.get("stock_qty", 10))
        safe_image_url = validate_safe_url(data.get("image_url"), "image_url", allow_relative=True)
        image_url = safe_image_url or ""
        normalized_translations = normalize_translations(
            data.get("translations"), PRODUCT_TRANSLATION_FIELDS
        )
        try:
            with company_session(ctx) as conn:
                db = orm_session(conn)
                db.add(
                    ProductModel(
                        id=pid,
                        company_id=ctx.company_id,
                        branch_id=branch_id,
                        category_id=cat_id,
                        sku=str(data["sku"]).strip().upper(),
                        name=str(data["name"]).strip(),
                        description=str(data.get("description", "")),
                        price_cents=int(data["price_cents"]),
                        stock_qty=stock_qty,
                        image_url=image_url,
                        translations_json=normalized_translations,
                    )
                )
                db.flush()
                if ctx.has_module(ModuleKey.INVENTORY):
                    inv_branch_id = branch_id
                    if inv_branch_id is None:
                        default_branch = branches_public.get_default_branch(ctx, conn=conn)
                        if default_branch is not None:
                            inv_branch_id = UUID(str(default_branch["id"]))
                    if inv_branch_id is not None:
                        inventory_public.ensure_initial_stock(
                            ctx,
                            product_id=pid,
                            branch_id=inv_branch_id,
                            stock_qty=stock_qty,
                            conn=conn,
                        )
        except IntegrityError as exc:
            raise ConflictError(f"SKU '{data['sku']}' already exists") from exc
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return {
            **data,
            "id": str(pid),
            "image_url": image_url,
            "translations": normalized_translations,
            "version_lock": 1,
        }

    def update_product(
        self, ctx: CompanyContext, product_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            with company_session(ctx) as conn:
                db = orm_session(conn)
                existing = db.scalar(
                    select(ProductModel).where(ProductModel.id == product_id).with_for_update()
                )
                if existing is None:
                    raise NotFoundError("Product not found")

                target_branch: UUID | None = existing.branch_id
                values: dict[str, Any] = {}
                explicit_stock: int | None = None

                if data.get("name") is not None:
                    clean_name = str(data["name"]).strip()
                    if len(clean_name) < 2:
                        raise ValidationError("Product name must be at least 2 characters")
                    values["name"] = clean_name

                if data.get("description") is not None:
                    values["description"] = str(data["description"])

                if "branch_id" in data:
                    branch_val = (
                        _parse_uuid(str(data["branch_id"]), "branch_id")
                        if data["branch_id"] is not None
                        else None
                    )
                    values["branch_id"] = branch_val
                    target_branch = branch_val

                if "category_id" in data:
                    cat_val = (
                        _parse_uuid(str(data["category_id"]), "category_id")
                        if data["category_id"] is not None
                        else None
                    )
                    values["category_id"] = cat_val

                if data.get("price_cents") is not None:
                    price = int(data["price_cents"])
                    if price < 0:
                        raise ValidationError("price_cents must be >= 0")
                    values["price_cents"] = price

                if data.get("stock_qty") is not None:
                    stock = int(data["stock_qty"])
                    if stock < 0:
                        raise ValidationError("stock_qty must be >= 0")
                    values["stock_qty"] = stock
                    explicit_stock = stock

                if "image_url" in data:
                    safe_img = validate_safe_url(
                        data["image_url"], "image_url", allow_relative=True
                    )
                    values["image_url"] = safe_img or ""

                if data.get("is_active") is not None:
                    values["is_active"] = bool(data["is_active"])

                if "translations" in data and data["translations"] is not None:
                    values["translations_json"] = normalize_translations(
                        data["translations"], PRODUCT_TRANSLATION_FIELDS
                    )

                expected_version = data.get("version_lock")
                if values:
                    values["version_lock"] = ProductModel.version_lock + 1
                    upd_stmt = update(ProductModel).where(ProductModel.id == product_id)
                    if expected_version is not None:
                        upd_stmt = upd_stmt.where(
                            ProductModel.version_lock == int(expected_version)
                        )
                    updated_id = db.scalar(upd_stmt.values(**values).returning(ProductModel.id))
                    if updated_id is None:
                        raise ConflictError(
                            f"Stale record version: expected v{expected_version}, "
                            f"current v{int(existing.version_lock)} — reload and retry"
                        )
                elif expected_version is not None and int(existing.version_lock) != int(
                    expected_version
                ):
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(existing.version_lock)} — reload and retry"
                    )

                if (
                    explicit_stock is not None
                    and target_branch is not None
                    and ctx.has_module(ModuleKey.INVENTORY)
                ):
                    inventory_public.ensure_initial_stock(
                        ctx,
                        product_id=product_id,
                        branch_id=target_branch,
                        stock_qty=explicit_stock,
                        conn=conn,
                    )
                    stock_map = inventory_public.get_branch_stock_map(
                        ctx, product_ids=[product_id], conn=conn
                    )
                    if product_id in stock_map:
                        db.execute(
                            update(ProductModel)
                            .where(ProductModel.id == product_id)
                            .values(stock_qty=stock_map[product_id])
                        )

                result = self._fetch_product_by_id(ctx, conn, product_id)
        except IntegrityError as exc:
            raise ValidationError("Invalid branch_id or category_id reference") from exc
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result

    def delete_product(self, ctx: CompanyContext, product_id: UUID) -> None:
        with company_session(ctx) as conn:
            deleted = orm_session(conn).scalar(
                delete(ProductModel).where(ProductModel.id == product_id).returning(ProductModel.id)
            )
            if deleted is None:
                raise NotFoundError("Product not found")
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")

    def list_public_sitemap_products(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products"):
                return []
            rows = (
                orm_session(active_conn)
                .execute(
                    select(ProductModel.sku, ProductModel.created_at)
                    .where(ProductModel.is_active.is_(True))
                    .order_by(ProductModel.created_at.desc())
                )
                .all()
            )
            return [{"sku": str(r[0]), "updated_at": r[1].isoformat()} for r in rows]

    def count_catalog_summary(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            db = orm_session(active_conn)
            categories = (
                int(db.scalar(select(func.count()).select_from(CategoryModel)) or 0)
                if table_exists(active_conn, ctx.schema_name, "categories")
                else 0
            )
            products = (
                int(db.scalar(select(func.count()).select_from(ProductModel)) or 0)
                if table_exists(active_conn, ctx.schema_name, "products")
                else 0
            )
            return {"categories": categories, "products": products}

    # --- Public Gateway Helpers (called via app.modules.commerce.public) ---

    def get_product_by_id(
        self,
        ctx: CompanyContext,
        product_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products"):
                return None
            model = orm_session(active_conn).scalar(
                select(ProductModel).where(ProductModel.id == product_id)
            )
            return self._serialize_product_brief(model) if model is not None else None

    def get_products_by_ids(
        self,
        ctx: CompanyContext,
        product_ids: Iterable[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]:
        unique_ids = list(dict.fromkeys(product_ids))
        if not unique_ids:
            return {}
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products"):
                return {}
            models = (
                orm_session(active_conn)
                .scalars(select(ProductModel).where(ProductModel.id.in_(unique_ids)))
                .all()
            )
            return {m.id: self._serialize_product_brief(m) for m in models}

    def list_active_products_brief(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products"):
                return []
            models = (
                orm_session(active_conn)
                .scalars(
                    select(ProductModel)
                    .where(ProductModel.is_active.is_(True))
                    .order_by(ProductModel.sku.asc())
                )
                .all()
            )
            return [self._serialize_product_brief(m) for m in models]

    def sync_product_total_stock(
        self,
        ctx: CompanyContext,
        *,
        product_id: UUID,
        total_stock_qty: int,
        conn: TransactionHandle,
    ) -> None:
        active_conn = narrow_connection(conn)
        if active_conn is None:
            raise TypeError("Expected SQLAlchemy Connection, got None")
        if not table_exists(active_conn, ctx.schema_name, "products"):
            return
        orm_session(active_conn).execute(
            update(ProductModel)
            .where(ProductModel.id == product_id)
            .values(stock_qty=max(0, int(total_stock_qty)))
        )

    def search_product_ids(
        self,
        ctx: CompanyContext,
        *,
        q: str,
        conn: TransactionHandle | None = None,
    ) -> list[UUID]:
        clean_q = q.strip()
        if not clean_q:
            return []
        pattern = f"%{clean_q}%"
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products"):
                return []
            return list(
                orm_session(active_conn)
                .scalars(
                    select(ProductModel.id).where(
                        or_(
                            ProductModel.sku.ilike(pattern),
                            ProductModel.name.ilike(pattern),
                        )
                    )
                )
                .all()
            )

    def bulk_upsert_products_from_csv(
        self,
        ctx: CompanyContext,
        *,
        rows: list[dict[str, Any]],
        actor_email: str,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]:
        _ = actor_email
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_session(ctx)
        imported = 0
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products"):
                return {"imported_rows": 0}
            db = orm_session(active_conn)
            for item in rows:
                stmt = pg_insert(ProductModel).values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    sku=str(item["sku"]),
                    name=str(item["name"]),
                    description=str(item["description"]),
                    price_cents=int(item["price_cents"]),
                    stock_qty=int(item["stock_qty"]),
                )
                db.execute(
                    stmt.on_conflict_do_update(
                        index_elements=[ProductModel.sku],
                        set_={
                            "name": stmt.excluded.name,
                            "price_cents": stmt.excluded.price_cents,
                            "stock_qty": stmt.excluded.stock_qty,
                        },
                    )
                )
                imported += 1
        if imported > 0:
            invalidate_after_commit(
                narrowed, delete_pattern=("public_portal", f"{ctx.company_id}:*")
            )
        return {"imported_rows": imported}
