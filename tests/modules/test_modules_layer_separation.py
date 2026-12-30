from __future__ import annotations

from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from scripts.check_architecture import scan_tree

from app.modules.accounting.application.service import AccountingApplicationService
from app.modules.accounting.infrastructure.repository import SqlAlchemyAccountingRepository
from app.modules.accounting.presentation import router as accounting_router
from app.modules.accounting.presentation import schemas as accounting_schemas
from app.modules.accounting.presentation.validators import (
    parse_uuid as parse_accounting_uuid,
)
from app.modules.accounting.presentation.validators import (
    validate_date_range,
    validate_journal_lines_balanced,
    validate_period_month,
)
from app.modules.async_jobs.application.service import AsyncJobsApplicationService
from app.modules.async_jobs.infrastructure.repository import SqlAlchemyAsyncJobsRepository
from app.modules.async_jobs.presentation import router as async_jobs_router
from app.modules.async_jobs.presentation.validators import validate_csv_upload
from app.modules.blog.application.service import BlogApplicationService
from app.modules.blog.infrastructure.repository import SqlAlchemyBlogRepository
from app.modules.blog.presentation import router as blog_router
from app.modules.blog.presentation import schemas as blog_schemas
from app.modules.blog.presentation.validators import validate_blog_update_payload
from app.modules.hrm.application.service import HrmApplicationService
from app.modules.hrm.infrastructure.repository import SqlAlchemyHrmRepository
from app.modules.hrm.presentation import router as hrm_router
from app.modules.hrm.presentation import schemas as hrm_schemas
from app.modules.hrm.presentation.validators import (
    parse_uuid as parse_hrm_uuid,
)
from app.modules.hrm.presentation.validators import (
    validate_pay_month,
)
from app.modules.lookup.application.service import LookupApplicationService
from app.modules.lookup.infrastructure.repository import SqlAlchemyLookupRepository
from app.modules.lookup.presentation import router as lookup_router
from app.modules.lookup.presentation import schemas as lookup_schemas
from app.modules.lookup.presentation.validators import validate_lookup_update_payload
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.infrastructure.cloud.factory import build_cloud_services
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_entire_app_tree_passes_architecture_scanner() -> None:
    violations = scan_tree(REPO_ROOT)
    assert violations == [], f"Unexpected architecture violations: {violations}"


def test_remaining_five_modules_layers_schemas_and_routes_exist() -> None:
    for name in ("ManualJournalLine", "ManualJournalRequest", "PeriodLockCreateRequest"):
        assert hasattr(accounting_schemas, name)
    for name in ("EmployeeCreateRequest", "EmployeeUpdateRequest", "PayrollRunRequest"):
        assert hasattr(hrm_schemas, name)
    for name in (
        "LookupRecordCreateRequest",
        "LookupRecordUpdateRequest",
        "LookupOrderCreateRequest",
    ):
        assert hasattr(lookup_schemas, name)
    for name in ("BlogPostCreateRequest", "BlogPostUpdateRequest"):
        assert hasattr(blog_schemas, name)

    def _count_operations(r: object) -> int:
        probe = FastAPI()
        probe.include_router(r)  # type: ignore[arg-type]
        return sum(len(methods) for methods in probe.openapi()["paths"].values())

    assert _count_operations(accounting_router.router) == 6
    assert _count_operations(hrm_router.router) == 6
    assert _count_operations(lookup_router.router) == 6
    assert _count_operations(blog_router.router) == 6
    assert _count_operations(async_jobs_router.router) == 5

    assert SqlAlchemyAccountingRepository() is not None
    assert SqlAlchemyHrmRepository() is not None
    assert SqlAlchemyLookupRepository() is not None
    assert SqlAlchemyBlogRepository() is not None
    assert SqlAlchemyAsyncJobsRepository() is not None


def test_remaining_five_modules_validators() -> None:
    sample_id = str(uuid4())
    assert str(parse_accounting_uuid(sample_id, "branch_id")) == sample_id
    with pytest.raises(ValidationError):
        parse_accounting_uuid("not-a-uuid", "branch_id")

    validate_date_range(date(2025, 1, 1), date(2025, 1, 31))
    with pytest.raises(ValidationError):
        validate_date_range(date(2025, 2, 1), date(2025, 1, 31))

    assert validate_period_month("2025-11") == "2025-11"
    with pytest.raises(ValidationError):
        validate_period_month("2025-13")

    validate_journal_lines_balanced([("1120", 1000, 0, "dr"), ("4000", 0, 1000, "cr")])
    with pytest.raises(ValidationError):
        validate_journal_lines_balanced([("1120", 1000, 0, "dr"), ("4000", 0, 900, "cr")])

    assert str(parse_hrm_uuid(sample_id, "branch_id")) == sample_id
    with pytest.raises(ValidationError):
        parse_hrm_uuid("bad-uuid", "branch_id")

    assert validate_pay_month("2025-11") == "2025-11"
    with pytest.raises(ValidationError):
        validate_pay_month("2025-00")

    validate_lookup_update_payload({"category": "certificate", "query_fee_cents": 250})
    with pytest.raises(ValidationError):
        validate_lookup_update_payload({"category": "x"})
    with pytest.raises(ValidationError):
        validate_lookup_update_payload({"query_fee_cents": -1})

    validate_blog_update_payload({"title": "Valid Title", "seo_title": "SEO"})
    with pytest.raises(ValidationError):
        validate_blog_update_payload({"title": "ab"})
    with pytest.raises(ValidationError):
        validate_blog_update_payload({"seo_title": "x" * 161})

    raw, fname = validate_csv_upload(b"sku,name\nA,B\n", "products.csv")
    assert raw == b"sku,name\nA,B\n"
    assert fname == "products.csv"
    assert validate_csv_upload(b"a,b\n", "../../etc/passwd")[1] == "passwd"
    assert validate_csv_upload(b"a,b\n", r"..\..\secret\items.csv")[1] == "items.csv"
    assert validate_csv_upload(b"a,b\n", r"C:\Users\admin\evil.csv")[1] == "evil.csv"
    assert validate_csv_upload(b"a,b\n", "..")[1] == "products.csv"
    assert validate_csv_upload(b"a,b\n", "/")[1] == "products.csv"
    with pytest.raises(ValidationError):
        validate_csv_upload(b"", "empty.csv")
    with pytest.raises(ValidationError):
        validate_csv_upload(b"\xff\xfe", "bad.csv")


def test_remaining_five_modules_application_services_read_paths() -> None:
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")

    accounting_svc = AccountingApplicationService()
    tb = accounting_svc.get_trial_balance(ctx)
    assert "trial_balance" in tb
    stmts = accounting_svc.get_financial_statements(ctx)
    assert "profit_and_loss" in stmts and "balance_sheet" in stmts
    assert isinstance(accounting_svc.list_period_locks(ctx), list)

    hrm_svc = HrmApplicationService()
    emps, total = hrm_svc.list_employees_paginated(ctx, page=1, page_size=5)
    assert isinstance(emps, list)
    assert total >= len(emps)
    assert isinstance(hrm_svc.list_payroll_runs(ctx), list)

    lookup_svc = LookupApplicationService()
    assert isinstance(lookup_svc.list_public_previews(ctx), list)
    assert isinstance(lookup_svc.list_admin_records(ctx), list)

    blog_svc = BlogApplicationService()
    assert isinstance(blog_svc.list_posts(ctx, published_only=True), list)
    assert isinstance(blog_svc.list_posts(ctx, published_only=False), list)

    settings = get_settings()
    cloud = build_cloud_services(settings)
    mail = SmtpMailAdapter()
    jobs_svc = AsyncJobsApplicationService(cloud=cloud, mail=mail)
    listed = jobs_svc.list_jobs(ctx)
    assert "jobs" in listed and "dlq" in listed
