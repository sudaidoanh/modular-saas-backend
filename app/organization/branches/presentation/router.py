from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import ConflictError, DomainError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/branches", tags=["branches"])


class BranchCreateRequest(BaseModel):
    code: str = Field(..., min_length=2, max_length=24)
    name: str = Field(..., min_length=2, max_length=120)
    city: str = ""
    address: str = ""
    manager_name: str = ""
    is_headquarters: bool = False


class SqlAlchemyBranchRepository:
    def list_branches(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, code, name, city, address, manager_name, "
                        "is_headquarters, is_active, created_at "
                        "FROM branches ORDER BY is_headquarters DESC, created_at ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [
                {**dict(r), "id": str(r["id"]), "created_at": r["created_at"].isoformat()}
                for r in rows
            ]

    def create_branch(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        bid = uuid4()
        try:
            with company_session(ctx) as conn:
                current_count = int(
                    conn.execute(text("SELECT COUNT(*) FROM branches")).scalar_one()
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

    def get_default_branch_id(self, ctx: CompanyContext) -> UUID:
        with company_session(ctx) as conn:
            row = conn.execute(
                text(
                    "SELECT id FROM branches ORDER BY is_headquarters DESC, created_at ASC LIMIT 1"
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
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyBranchRepository().create_branch(ctx, body.model_dump())
    except DomainError as exc:
        raise_http_from_domain(exc)
