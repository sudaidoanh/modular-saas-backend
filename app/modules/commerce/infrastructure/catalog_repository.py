from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, RowMapping, text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.rules import (
    CATEGORY_TRANSLATION_FIELDS,
    PRODUCT_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


class SqlAlchemyCatalogRepository:
    @staticmethod
    def _serialize_category(row: RowMapping) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "slug": str(row["slug"]),
            "description": str(row["description"] or ""),
            "icon": str(row["icon"]),
            "sort_order": int(row["sort_order"]),
            "is_visible": bool(row["is_visible"]),
            "translations": parse_translations_json(row["translations_json"]),
            "version_lock": int(row["version_lock"]),
        }

    @staticmethod
    def _serialize_product(row: RowMapping, *, include_created_at: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": str(row["id"]),
            "branch_id": str(row["branch_id"]) if row["branch_id"] else None,
            "branch_name": row["branch_name"],
            "category_id": str(row["category_id"]) if row["category_id"] else None,
            "category_name": row["category_name"],
            "category_slug": row["category_slug"],
            "sku": str(row["sku"]),
            "name": str(row["name"]),
            "description": str(row["description"] or ""),
            "price_cents": int(row["price_cents"]),
            "currency": str(row["currency"]),
            "stock_qty": int(row["stock_qty"]),
            "image_url": str(row["image_url"] or ""),
            "is_active": bool(row["is_active"]),
            "translations": parse_translations_json(row["translations_json"]),
            "version_lock": int(row["version_lock"]),
        }
        if include_created_at and "created_at" in row:
            out["created_at"] = row["created_at"].isoformat()
        return out

    def list_categories(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> list[dict[str, Any]]:
        cm = nullcontext(conn) if conn is not None else company_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "categories"):
                return []
            rows = (
                active_conn.execute(
                    text(
                        "SELECT id, name, slug, description, icon, sort_order, is_visible, "
                        "translations_json, version_lock "
                        "FROM categories ORDER BY sort_order ASC, name ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [self._serialize_category(r) for r in rows]

    def list_categories_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        is_visible: bool | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append("(name ILIKE :q_name OR slug ILIKE :q_slug)")
            params["q_name"] = pattern
            params["q_slug"] = pattern
        if is_visible is not None:
            where_clauses.append("is_visible = :vis_val")
            params["vis_val"] = is_visible

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(
                    text(f"SELECT COUNT(*) FROM categories {where_sql}"), params
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT id, name, slug, description, icon, sort_order, is_visible, "
                        f"translations_json, version_lock FROM categories {where_sql} "
                        "ORDER BY sort_order ASC, name ASC, id ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            return [self._serialize_category(r) for r in rows], total_count

    def get_category(self, ctx: CompanyContext, category_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, name, slug, description, icon, sort_order, is_visible, "
                        "translations_json, version_lock FROM categories WHERE id = :cat_id"
                    ),
                    {"cat_id": category_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Category not found")
            return self._serialize_category(row)

    def create_category(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        cid = uuid4()
        normalized_translations = normalize_translations(
            data.get("translations"), CATEGORY_TRANSLATION_FIELDS
        )
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO categories "
                        "(id, company_id, name, slug, description, icon, sort_order, is_visible, "
                        "translations_json) "
                        "VALUES (:id, :cid, :name, :slug, :desc, :icon, :sort, :vis, "
                        "CAST(:trans AS jsonb))"
                    ),
                    {
                        "id": cid,
                        "cid": ctx.company_id,
                        "name": str(data["name"]).strip(),
                        "slug": str(data["slug"]).strip().lower(),
                        "desc": str(data.get("description", "")),
                        "icon": str(data.get("icon", "tag")),
                        "sort": int(data.get("sort_order", 0)),
                        "vis": bool(data.get("is_visible", True)),
                        "trans": json.dumps(normalized_translations),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Category slug '{data['slug']}' already exists") from exc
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
                existing = (
                    conn.execute(
                        text(
                            "SELECT id, name, slug, description, icon, sort_order, is_visible, "
                            "translations_json, version_lock FROM categories WHERE id = :cat_id"
                        ),
                        {"cat_id": category_id},
                    )
                    .mappings()
                    .first()
                )
                if not existing:
                    raise NotFoundError("Category not found")

                set_clauses: list[str] = []
                params: dict[str, Any] = {"cat_id": category_id}

                if data.get("name") is not None:
                    clean_name = str(data["name"]).strip()
                    if len(clean_name) < 2:
                        raise ValidationError("Category name must be at least 2 characters")
                    set_clauses.append("name = :name_val")
                    params["name_val"] = clean_name

                if data.get("slug") is not None:
                    clean_slug = str(data["slug"]).strip().lower()
                    if len(clean_slug) < 2:
                        raise ValidationError("Category slug must be at least 2 characters")
                    set_clauses.append("slug = :slug_val")
                    params["slug_val"] = clean_slug

                if data.get("description") is not None:
                    set_clauses.append("description = :desc_val")
                    params["desc_val"] = str(data["description"])

                if data.get("sort_order") is not None:
                    set_clauses.append("sort_order = :sort_val")
                    params["sort_val"] = int(data["sort_order"])

                if data.get("is_visible") is not None:
                    set_clauses.append("is_visible = :vis_val")
                    params["vis_val"] = bool(data["is_visible"])

                if "translations" in data and data["translations"] is not None:
                    norm_trans = normalize_translations(
                        data["translations"], CATEGORY_TRANSLATION_FIELDS
                    )
                    set_clauses.append("translations_json = CAST(:trans_val AS jsonb)")
                    params["trans_val"] = json.dumps(norm_trans)

                expected_version = data.get("version_lock")
                if not set_clauses:
                    if expected_version is not None and int(existing["version_lock"]) != int(
                        expected_version
                    ):
                        raise ConflictError(
                            f"Stale record version: expected v{expected_version}, "
                            f"current v{int(existing['version_lock'])} — reload and retry"
                        )
                    return self._serialize_category(existing)

                set_clauses.append("version_lock = version_lock + 1")
                where_sql = "WHERE id = :cat_id"
                if expected_version is not None:
                    where_sql += " AND version_lock = :expected_version"
                    params["expected_version"] = int(expected_version)

                updated = (
                    conn.execute(
                        text(
                            f"UPDATE categories SET {', '.join(set_clauses)} "
                            f"{where_sql} "
                            "RETURNING id, name, slug, description, icon, sort_order, is_visible, "
                            "translations_json, version_lock"
                        ),
                        params,
                    )
                    .mappings()
                    .first()
                )
                if not updated:
                    cur = (
                        conn.execute(
                            text("SELECT version_lock FROM categories WHERE id = :cat_id"),
                            {"cat_id": category_id},
                        )
                        .mappings()
                        .first()
                    )
                    if cur:
                        raise ConflictError(
                            f"Stale record version: expected v{expected_version}, "
                            f"current v{int(cur['version_lock'])} — reload and retry"
                        )
                    raise NotFoundError("Category not found")
                return self._serialize_category(updated)
        except IntegrityError as exc:
            raise ConflictError(f"Category slug '{data.get('slug')}' already exists") from exc

    def delete_category(self, ctx: CompanyContext, category_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(text("DELETE FROM categories WHERE id = :id"), {"id": category_id})
            if res.rowcount == 0:
                raise NotFoundError("Category not found")

    @staticmethod
    def _fetch_product_by_id(conn: Connection, product_id: UUID) -> dict[str, Any]:
        row = (
            conn.execute(
                text(
                    "SELECT p.id, p.branch_id, b.name AS branch_name, p.category_id, "
                    "c.name AS category_name, c.slug AS category_slug, p.sku, p.name, "
                    "p.description, p.price_cents, p.currency, p.stock_qty, p.image_url, "
                    "p.is_active, p.translations_json, p.version_lock "
                    "FROM products p "
                    "LEFT JOIN categories c ON c.id = p.category_id "
                    "LEFT JOIN branches b ON b.id = p.branch_id "
                    "WHERE p.id = :prod_id"
                ),
                {"prod_id": product_id},
            )
            .mappings()
            .first()
        )
        if not row:
            raise NotFoundError("Product not found")
        return SqlAlchemyCatalogRepository._serialize_product(row)

    def get_product(self, ctx: CompanyContext, product_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            return self._fetch_product_by_id(conn, product_id)

    def list_products(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        branch_id: str | None = None,
        *,
        conn: Connection | None = None,
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT p.id, p.branch_id, b.name AS branch_name, p.category_id, "
            "c.name AS category_name, c.slug AS category_slug, p.sku, p.name, p.description, "
            "p.price_cents, p.currency, p.stock_qty, p.image_url, p.is_active, "
            "p.translations_json, p.version_lock "
            "FROM products p "
            "LEFT JOIN categories c ON c.id = p.category_id "
            "LEFT JOIN branches b ON b.id = p.branch_id WHERE 1=1 "
        )
        params: dict[str, Any] = {}
        if category_slug:
            query += "AND c.slug = :cslug "
            params["cslug"] = category_slug
        if branch_id:
            query += "AND (p.branch_id = :bid OR p.branch_id IS NULL) "
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        query += "ORDER BY p.created_at DESC"
        cm = nullcontext(conn) if conn is not None else company_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products") or not table_exists(
                active_conn, ctx.schema_name, "categories"
            ):
                return []
            rows = active_conn.execute(text(query), params).mappings().all()
            return [self._serialize_product(r) for r in rows]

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
        conn: Connection | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        from_clause = (
            "FROM products p "
            "LEFT JOIN categories c ON c.id = p.category_id "
            "LEFT JOIN branches b ON b.id = p.branch_id "
        )
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if active_only:
            where_clauses.append("p.is_active = TRUE")
        if category_slug:
            where_clauses.append("c.slug = :cslug")
            params["cslug"] = category_slug.strip().lower()
        if category_id:
            where_clauses.append("p.category_id = :catid")
            params["catid"] = _parse_uuid(category_id, "category_id")
        if branch_id:
            where_clauses.append("(p.branch_id = :bid OR p.branch_id IS NULL)")
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append("(p.name ILIKE :q_name OR p.sku ILIKE :q_sku)")
            params["q_name"] = pattern
            params["q_sku"] = pattern

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        cm = nullcontext(conn) if conn is not None else company_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "products") or not table_exists(
                active_conn, ctx.schema_name, "categories"
            ):
                return [], 0
            total_count = int(
                active_conn.execute(
                    text(f"SELECT COUNT(*) {from_clause}{where_sql}"), params
                ).scalar_one()
            )
            rows = (
                active_conn.execute(
                    text(
                        "SELECT p.id, p.branch_id, b.name AS branch_name, p.category_id, "
                        "c.name AS category_name, c.slug AS category_slug, p.sku, p.name, "
                        "p.description, p.price_cents, p.currency, p.stock_qty, p.image_url, "
                        "p.is_active, p.translations_json, p.version_lock "
                        f"{from_clause}{where_sql} "
                        "ORDER BY p.created_at DESC, p.id ASC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            return [self._serialize_product(r) for r in rows], total_count

    def get_public_product_by_sku(
        self, ctx: CompanyContext, sku: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT p.id, p.branch_id, b.name AS branch_name, p.category_id, "
                        "c.name AS category_name, c.slug AS category_slug, p.sku, p.name, "
                        "p.description, p.price_cents, p.currency, p.stock_qty, p.image_url, "
                        "p.is_active, p.translations_json, p.version_lock, p.created_at "
                        "FROM products p "
                        "LEFT JOIN categories c ON c.id = p.category_id "
                        "LEFT JOIN branches b ON b.id = p.branch_id "
                        "WHERE upper(p.sku) = upper(:sku) AND p.is_active = TRUE"
                    ),
                    {"sku": sku.strip()},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError(f"Product '{sku}' not found")

            stock_rows: list[Any] = []
            if ctx.has_module(ModuleKey.INVENTORY):
                stock_rows = list(
                    conn.execute(
                        text(
                            "SELECT bi.branch_id, b.name AS branch_name, b.city, bi.stock_qty "
                            "FROM branch_inventory bi "
                            "JOIN branches b ON b.id = bi.branch_id "
                            "WHERE bi.product_id = :pid AND b.is_active = TRUE "
                            "ORDER BY b.is_headquarters DESC, b.name ASC"
                        ),
                        {"pid": row["id"]},
                    )
                    .mappings()
                    .all()
                )
            product = self._serialize_product(row, include_created_at=True)
            branch_stock = [
                {
                    "branch_id": str(sr["branch_id"]),
                    "branch_name": str(sr["branch_name"]),
                    "city": str(sr["city"]),
                    "stock_qty": int(sr["stock_qty"]),
                }
                for sr in stock_rows
            ]
            return product, branch_stock

    def list_active_product_skus(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT sku, created_at FROM products "
                        "WHERE is_active = TRUE ORDER BY created_at DESC"
                    )
                )
                .mappings()
                .all()
            )
            return [{"sku": str(r["sku"]), "updated_at": r["created_at"].isoformat()} for r in rows]

    def get_product_branch_id(self, ctx: CompanyContext, product_id: UUID) -> str | None:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text("SELECT branch_id FROM products WHERE id = :prod_id"),
                    {"prod_id": product_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Product not found")
            return str(row["branch_id"]) if row["branch_id"] is not None else None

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
                conn.execute(
                    text(
                        "INSERT INTO products (id, company_id, branch_id, category_id, sku, name, "
                        "description, price_cents, stock_qty, image_url, translations_json) "
                        "VALUES (:id, :cid, :bid, :catid, :sku, :name, :desc, :price, :stock, "
                        ":img, CAST(:trans AS jsonb))"
                    ),
                    {
                        "id": pid,
                        "cid": ctx.company_id,
                        "bid": branch_id,
                        "catid": cat_id,
                        "sku": str(data["sku"]).strip().upper(),
                        "name": str(data["name"]).strip(),
                        "desc": str(data.get("description", "")),
                        "price": int(data["price_cents"]),
                        "stock": stock_qty,
                        "img": image_url,
                        "trans": json.dumps(normalized_translations),
                    },
                )
                if ctx.has_module(ModuleKey.INVENTORY):
                    inv_branch_id = branch_id
                    if inv_branch_id is None:
                        default_branch = conn.execute(
                            text(
                                "SELECT id FROM branches "
                                "WHERE is_active = TRUE "
                                "ORDER BY is_headquarters DESC, created_at ASC LIMIT 1"
                            )
                        ).first()
                        if default_branch:
                            inv_branch_id = UUID(str(default_branch[0]))
                    if inv_branch_id is not None:
                        conn.execute(
                            text(
                                "INSERT INTO branch_inventory "
                                "(id, company_id, branch_id, product_id, stock_qty) "
                                "VALUES (:id, :cid, :bid, :pid, :qty) "
                                "ON CONFLICT (branch_id, product_id) "
                                "DO UPDATE SET stock_qty = EXCLUDED.stock_qty, updated_at = NOW()"
                            ),
                            {
                                "id": uuid4(),
                                "cid": ctx.company_id,
                                "bid": inv_branch_id,
                                "pid": pid,
                                "qty": stock_qty,
                            },
                        )
        except IntegrityError as exc:
            raise ConflictError(f"SKU '{data['sku']}' already exists") from exc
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
                existing = (
                    conn.execute(
                        text(
                            "SELECT id, branch_id, version_lock "
                            "FROM products WHERE id = :prod_id FOR UPDATE"
                        ),
                        {"prod_id": product_id},
                    )
                    .mappings()
                    .first()
                )
                if not existing:
                    raise NotFoundError("Product not found")

                target_branch: UUID | None = (
                    UUID(str(existing["branch_id"])) if existing["branch_id"] is not None else None
                )
                set_clauses: list[str] = []
                params: dict[str, Any] = {"prod_id": product_id}
                explicit_stock: int | None = None

                if data.get("name") is not None:
                    clean_name = str(data["name"]).strip()
                    if len(clean_name) < 2:
                        raise ValidationError("Product name must be at least 2 characters")
                    set_clauses.append("name = :name_val")
                    params["name_val"] = clean_name

                if data.get("description") is not None:
                    set_clauses.append("description = :desc_val")
                    params["desc_val"] = str(data["description"])

                if "branch_id" in data:
                    branch_val = (
                        _parse_uuid(str(data["branch_id"]), "branch_id")
                        if data["branch_id"] is not None
                        else None
                    )
                    set_clauses.append("branch_id = :branch_id_val")
                    params["branch_id_val"] = branch_val
                    target_branch = branch_val

                if "category_id" in data:
                    cat_val = (
                        _parse_uuid(str(data["category_id"]), "category_id")
                        if data["category_id"] is not None
                        else None
                    )
                    set_clauses.append("category_id = :category_id_val")
                    params["category_id_val"] = cat_val

                if data.get("price_cents") is not None:
                    price = int(data["price_cents"])
                    if price < 0:
                        raise ValidationError("price_cents must be >= 0")
                    set_clauses.append("price_cents = :price_val")
                    params["price_val"] = price

                if data.get("stock_qty") is not None:
                    stock = int(data["stock_qty"])
                    if stock < 0:
                        raise ValidationError("stock_qty must be >= 0")
                    set_clauses.append("stock_qty = :stock_val")
                    params["stock_val"] = stock
                    explicit_stock = stock

                if "image_url" in data:
                    safe_img = validate_safe_url(
                        data["image_url"], "image_url", allow_relative=True
                    )
                    set_clauses.append("image_url = :img_val")
                    params["img_val"] = safe_img or ""

                if data.get("is_active") is not None:
                    set_clauses.append("is_active = :active_val")
                    params["active_val"] = bool(data["is_active"])

                if "translations" in data and data["translations"] is not None:
                    norm_trans = normalize_translations(
                        data["translations"], PRODUCT_TRANSLATION_FIELDS
                    )
                    set_clauses.append("translations_json = CAST(:trans_val AS jsonb)")
                    params["trans_val"] = json.dumps(norm_trans)

                expected_version = data.get("version_lock")
                if set_clauses:
                    set_clauses.append("version_lock = version_lock + 1")
                    where_sql = "WHERE id = :prod_id"
                    if expected_version is not None:
                        where_sql += " AND version_lock = :expected_version"
                        params["expected_version"] = int(expected_version)
                    res = conn.execute(
                        text(f"UPDATE products SET {', '.join(set_clauses)} {where_sql}"),
                        params,
                    )
                    if res.rowcount == 0:
                        raise ConflictError(
                            f"Stale record version: expected v{expected_version}, "
                            f"current v{int(existing['version_lock'])} — reload and retry"
                        )
                elif expected_version is not None and int(existing["version_lock"]) != int(
                    expected_version
                ):
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(existing['version_lock'])} — reload and retry"
                    )

                if (
                    explicit_stock is not None
                    and target_branch is not None
                    and ctx.has_module(ModuleKey.INVENTORY)
                ):
                    conn.execute(
                        text(
                            "INSERT INTO branch_inventory "
                            "(id, company_id, branch_id, product_id, stock_qty, updated_at) "
                            "VALUES (:id, :cid, :bid, :pid, :qty, NOW()) "
                            "ON CONFLICT (branch_id, product_id) "
                            "DO UPDATE SET stock_qty = EXCLUDED.stock_qty, updated_at = NOW()"
                        ),
                        {
                            "id": uuid4(),
                            "cid": ctx.company_id,
                            "bid": target_branch,
                            "pid": product_id,
                            "qty": explicit_stock,
                        },
                    )
                    conn.execute(
                        text(
                            "UPDATE products "
                            "SET stock_qty = COALESCE("
                            "(SELECT SUM(stock_qty) FROM branch_inventory "
                            "WHERE product_id = :pid_sum), 0) "
                            "WHERE id = :pid_upd"
                        ),
                        {"pid_sum": product_id, "pid_upd": product_id},
                    )

                return self._fetch_product_by_id(conn, product_id)
        except IntegrityError as exc:
            raise ValidationError("Invalid branch_id or category_id reference") from exc

    def delete_product(self, ctx: CompanyContext, product_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(text("DELETE FROM products WHERE id = :id"), {"id": product_id})
            if res.rowcount == 0:
                raise NotFoundError("Product not found")

    def list_public_sitemap_products(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> list[dict[str, Any]]:
        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            if not table_exists(active_conn, ctx.schema_name, "products"):
                return []
            rows = (
                active_conn.execute(
                    text(
                        "SELECT sku, created_at FROM products "
                        "WHERE is_active = TRUE ORDER BY created_at DESC"
                    )
                )
                .mappings()
                .all()
            )
            return [{"sku": str(r["sku"]), "updated_at": r["created_at"].isoformat()} for r in rows]

        if conn is not None:
            return _query(conn)
        with company_session(ctx) as session_conn:
            return _query(session_conn)

    def count_catalog_summary(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> dict[str, int]:
        def _query(active_conn: Connection) -> dict[str, int]:
            categories = (
                int(active_conn.execute(text("SELECT COUNT(*) FROM categories")).scalar_one())
                if table_exists(active_conn, ctx.schema_name, "categories")
                else 0
            )
            products = (
                int(active_conn.execute(text("SELECT COUNT(*) FROM products")).scalar_one())
                if table_exists(active_conn, ctx.schema_name, "products")
                else 0
            )
            return {"categories": categories, "products": products}

        if conn is not None:
            return _query(conn)
        with company_session(ctx) as session_conn:
            return _query(session_conn)
