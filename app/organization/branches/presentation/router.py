from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Connection, RowMapping, text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    DomainError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/branches", tags=["branches"])

_BRANCH_COLUMNS = (
    "id, code, name, city, address, manager_name, is_headquarters, is_active, created_at"
)


class BranchCreateRequest(BaseModel):
    code: str = Field(..., min_length=2, max_length=24)
    name: str = Field(..., min_length=2, max_length=120)
    city: str = ""
    address: str = ""
    manager_name: str = ""
    is_headquarters: bool = False


class BranchUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    city: str | None = Field(default=None, max_length=80)
    address: str | None = None
    manager_name: str | None = Field(default=None, max_length=120)
    is_active: bool | None = None


class SqlAlchemyBranchRepository:
    @staticmethod
    def _serialize_branch(row: RowMapping) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "code": str(row["code"]),
            "name": str(row["name"]),
            "city": str(row["city"]),
            "address": str(row["address"]),
            "manager_name": str(row["manager_name"]),
            "is_headquarters": bool(row["is_headquarters"]),
            "is_active": bool(row["is_active"]),
            "created_at": row["created_at"].isoformat(),
        }

    @staticmethod
    def _get_branch_or_404(conn: Connection, branch_id: UUID) -> RowMapping:
        row = (
            conn.execute(
                text(f"SELECT {_BRANCH_COLUMNS} FROM branches WHERE id = :id"),
                {"id": branch_id},
            )
            .mappings()
            .first()
        )
        if not row:
            raise NotFoundError(f"Branch '{branch_id}' not found")
        return row

    @staticmethod
    def _assert_can_deactivate(conn: Connection, branch: RowMapping, branch_id: UUID) -> None:
        if bool(branch["is_headquarters"]):
            raise ValidationError("Headquarters branch cannot be archived")
        other_active = int(
            conn.execute(
                text("SELECT COUNT(*) FROM branches WHERE is_active = TRUE AND id <> :id"),
                {"id": branch_id},
            ).scalar_one()
        )
        if other_active == 0:
            raise ValidationError("Cannot archive the last active branch")

    def list_branches(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        f"SELECT {_BRANCH_COLUMNS} FROM branches "
                        "ORDER BY is_headquarters DESC, created_at ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [self._serialize_branch(r) for r in rows]

    def create_branch(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        bid = uuid4()
        try:
            with company_session(ctx) as conn:
                current_count = int(
                    conn.execute(
                        text("SELECT COUNT(*) FROM branches WHERE is_active = TRUE")
                    ).scalar_one()
                )
                if current_count >= ctx.max_branches:
                    raise ValidationError(
                        f"Branch limit reached ({ctx.max_branches}) for plan '{ctx.plan_code}'. "
                        "Upgrade your subscription plan to add more branches."
                    )
                conn.execute(
                    text(
                        "INSERT INTO branches (id, company_id, code, name, city, address, "
                        "manager_name, is_headquarters) "
                        "VALUES (:id, :cid, :code, :name, :city, :addr, :mgr, :hq)"
                    ),
                    {
                        "id": bid,
                        "cid": ctx.company_id,
                        "code": str(data["code"]).strip().upper(),
                        "name": str(data["name"]).strip(),
                        "city": str(data.get("city", "")).strip(),
                        "addr": str(data.get("address", "")).strip(),
                        "mgr": str(data.get("manager_name", "")).strip(),
                        "hq": bool(data.get("is_headquarters", False)),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Branch code '{data['code']}' already exists") from exc
        return {**data, "id": str(bid), "code": str(data["code"]).strip().upper()}

    def update_branch(
        self, ctx: CompanyContext, branch_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            existing = self._get_branch_or_404(conn, branch_id)

            if data.get("is_active") is False:
                self._assert_can_deactivate(conn, existing, branch_id)
            elif data.get("is_active") is True and not bool(existing["is_active"]):
                active_count = int(
                    conn.execute(
                        text("SELECT COUNT(*) FROM branches WHERE is_active = TRUE")
                    ).scalar_one()
                )
                if active_count >= ctx.max_branches:
                    raise ValidationError(
                        f"Branch limit reached ({ctx.max_branches}) for plan '{ctx.plan_code}'. "
                        "Upgrade your subscription plan to add more branches."
                    )

            set_clauses: list[str] = []
            params: dict[str, Any] = {"branch_id": branch_id}

            if data.get("name") is not None:
                clean_name = str(data["name"]).strip()
                if len(clean_name) < 2:
                    raise ValidationError("Branch name must be at least 2 characters")
                set_clauses.append("name = :name_val")
                params["name_val"] = clean_name

            for col, param_name in (
                ("city", "city_val"),
                ("address", "addr_val"),
                ("manager_name", "mgr_val"),
            ):
                if data.get(col) is not None:
                    set_clauses.append(f"{col} = :{param_name}")
                    params[param_name] = str(data[col]).strip()

            if data.get("is_active") is not None:
                if not isinstance(data["is_active"], bool):
                    raise ValidationError("is_active must be a boolean")
                set_clauses.append("is_active = :active_val")
                params["active_val"] = data["is_active"]

            if not set_clauses:
                return self._serialize_branch(existing)

            updated = (
                conn.execute(
                    text(
                        f"UPDATE branches SET {', '.join(set_clauses)} "
                        f"WHERE id = :branch_id RETURNING {_BRANCH_COLUMNS}"
                    ),
                    params,
                )
                .mappings()
                .one()
            )
            return self._serialize_branch(updated)

    def archive_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            branch = self._get_branch_or_404(conn, branch_id)
            self._assert_can_deactivate(conn, branch, branch_id)
            archived = (
                conn.execute(
                    text(
                        f"UPDATE branches SET is_active = FALSE "
                        f"WHERE id = :id RETURNING {_BRANCH_COLUMNS}"
                    ),
                    {"id": branch_id},
                )
                .mappings()
                .one()
            )
            return self._serialize_branch(archived)

    def get_default_branch_id(self, ctx: CompanyContext) -> UUID:
        with company_session(ctx) as conn:
            row = conn.execute(
                text(
                    "SELECT id FROM branches "
                    "WHERE is_active = TRUE "
                    "ORDER BY is_headquarters DESC, created_at ASC LIMIT 1"
                )
            ).first()
            if not row:
                raise ValidationError("Company has no active branches configured")
            return UUID(str(row[0]))


@router.get("")
def list_branches(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> list[dict[str, Any]]:
    return SqlAlchemyBranchRepository().list_branches(ctx)


@router.post("", status_code=201)
def create_branch(
    body: BranchCreateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    if principal.branch_scope_for(ctx.slug) is not None:
        raise HTTPException(
            status_code=403,
            detail="Branch-scoped users cannot create new company branches",
        )
    try:
        return SqlAlchemyBranchRepository().create_branch(ctx, body.model_dump())
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/{branch_id}")
def update_branch(
    branch_id: UUID,
    body: BranchUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, str(branch_id))
    try:
        return SqlAlchemyBranchRepository().update_branch(
            ctx, branch_id, body.model_dump(exclude_unset=True)
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/{branch_id}")
def archive_branch(
    branch_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, str(branch_id))
    try:
        return SqlAlchemyBranchRepository().archive_branch(ctx, branch_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
