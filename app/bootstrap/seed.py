from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import exists, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.modules.accounting import public as accounting_public
from app.modules.blog.infrastructure.models import BlogPostModel
from app.modules.commerce.infrastructure.models import CategoryModel, ProductModel
from app.modules.hrm.infrastructure.models import EmployeeModel
from app.modules.inventory.infrastructure.models import BranchInventoryModel
from app.modules.lookup.infrastructure.models import LookupRecordModel
from app.organization.branches.infrastructure.models import BranchModel
from app.organization.identity.infrastructure.models import (
    CompanyMembershipModel,
    UserModel,
)
from app.organization.kanban.infrastructure.models import KanbanTaskModel
from app.organization.workspace.infrastructure.models import WorkspaceUiConfigModel
from app.platform.companies import public as companies_public
from app.platform.companies.infrastructure.models import CompanyModuleSubscriptionModel
from app.platform.plans import public as plans_public
from app.platform.support.infrastructure.models import (
    PlatformMessageModel,
    SupportTicketMessageModel,
    SupportTicketModel,
)
from app.shared_kernel.domain.constants import ModuleKey, PlanCode, Role
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.migrations import (
    SCHEMA_BOOTSTRAP_ADVISORY_LOCK,
    run_all_migrations,
)
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    company_session,
    owner_advisory_lock,
)
from app.shared_kernel.infrastructure.security.jwt_service import hash_password


def initialize_company_workspace(ctx: CompanyContext) -> None:
    """Seeds core workspace + only the modules currently enabled for the company."""
    if ctx.has_module(ModuleKey.ACCOUNTING):
        accounting_public.ensure_default_chart_of_accounts(ctx)

    is_fashion = ctx.industry == "fashion"
    is_tech = ctx.industry == "electronics"
    accent = "#C2410C" if is_fashion else ("#1D4ED8" if is_tech else "#0F766E")

    with company_session(ctx) as conn:
        hq_id = uuid4()
        b2_id = uuid4()
        branch_count = int(conn.execute(select(func.count()).select_from(BranchModel)).scalar_one())
        if branch_count == 0:
            conn.execute(
                insert(BranchModel),
                [
                    {
                        "id": hq_id,
                        "company_id": ctx.company_id,
                        "code": "HQ-HCM",
                        "name": f"{ctx.name} — HQ District 1",
                        "city": "Ho Chi Minh City",
                        "address": "District 1 Flagship",
                        "manager_name": "Minh Le",
                        "is_headquarters": True,
                    },
                    {
                        "id": b2_id,
                        "company_id": ctx.company_id,
                        "code": "BR-HN",
                        "name": f"{ctx.name} — Hanoi Branch",
                        "city": "Hanoi",
                        "address": "Hoan Kiem Hub",
                        "manager_name": "Lan Tran",
                        "is_headquarters": False,
                    },
                ],
            )
        else:
            existing_hq = conn.execute(
                select(BranchModel.id).order_by(BranchModel.is_headquarters.desc()).limit(1)
            ).scalar_one_or_none()
            if existing_hq is not None:
                hq_id = existing_hq

        ui_count = int(
            conn.execute(select(func.count()).select_from(WorkspaceUiConfigModel)).scalar_one()
        )
        if ui_count == 0:
            menu = [
                {"label": "Catalog", "href": "#catalog"},
                {"label": "Paid Lookup", "href": "#lookup"},
                {"label": "Journal & Blog", "href": "#blog"},
            ]
            blocks = [
                {
                    "id": "hero",
                    "type": "hero",
                    "title": (
                        "Season 04 — Multi-Branch Utility Retail"
                        if is_fashion
                        else (
                            "CNC Hardware & Verified Serial Registry"
                            if is_tech
                            else f"{ctx.name} — Modular Business Portal"
                        )
                    ),
                    "subtitle": (
                        f"Operating across multiple branches on isolated schema {ctx.schema_name} "
                        "with automated Accounting, HRM, Paid Lookup & 1% Monthly Platform Billing."
                    ),
                    "cta_label": "Browse Catalog",
                    "enabled": True,
                },
                {
                    "id": "announcement",
                    "type": "announcement",
                    "title": (
                        f"Plan: {ctx.plan_code.upper()} · Multi-Branch Commerce + Accounting + "
                        "Paid Lookup + Blog CMS"
                    ),
                    "subtitle": "",
                    "cta_label": "",
                    "enabled": True,
                },
                {
                    "id": "featured",
                    "type": "featured_products",
                    "title": "Featured Products",
                    "subtitle": "Orders automatically post double-entry journals & 1% commission.",
                    "cta_label": "Add to Cart",
                    "enabled": True,
                },
            ]
            sidebar = [
                {"id": "dashboard", "label": "Overview", "path": "/admin", "enabled": True},
                {"id": "kanban", "label": "Kanban Board", "path": "/admin/kanban", "enabled": True},
                {"id": "branches", "label": "Branches", "path": "/admin/branches", "enabled": True},
                {
                    "id": "billing",
                    "label": "Subscription & 1% Billing",
                    "path": "/admin/billing",
                    "enabled": True,
                },
                {
                    "id": "catalog",
                    "label": "Commerce Catalog",
                    "path": "/admin/catalog",
                    "enabled": True,
                },
                {
                    "id": "orders",
                    "label": "Orders & Refunds",
                    "path": "/admin/orders",
                    "enabled": True,
                },
                {
                    "id": "accounting",
                    "label": "Accounting Ledger",
                    "path": "/admin/accounting",
                    "enabled": True,
                },
                {"id": "hrm", "label": "HRM & Staff", "path": "/admin/hrm", "enabled": True},
                {"id": "lookup", "label": "Paid Lookup", "path": "/admin/lookup", "enabled": True},
                {"id": "blog", "label": "Blog CMS", "path": "/admin/blog", "enabled": True},
                {
                    "id": "builder",
                    "label": "UI & SEO Builder",
                    "path": "/admin/builder",
                    "enabled": True,
                },
                {"id": "jobs", "label": "Floci Async Jobs", "path": "/admin/jobs", "enabled": True},
                {
                    "id": "isolation",
                    "label": "3-Layer RLS Proof",
                    "path": "/admin/isolation",
                    "enabled": True,
                },
            ]
            panels = [
                {"id": "revenue", "title": "Paid Commerce GMV", "enabled": True},
                {"id": "commission", "title": "1% Platform Fee (Due 1st)", "enabled": True},
                {"id": "branches", "title": "Active Branches & Staff", "enabled": True},
                {"id": "accounting", "title": "Balanced Ledger Journals", "enabled": True},
            ]
            conn.execute(
                insert(WorkspaceUiConfigModel).values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    brand_name=ctx.name,
                    tagline=f"Modular {ctx.industry} enterprise portal",
                    accent_color=accent,
                    surface_theme="light",
                    seo_title=f"{ctx.name} — Official Storefront, Lookup & Journal",
                    seo_description=(
                        f"Shop {ctx.name}, verify authentic serials via paid lookup, and read "
                        "official editorial updates."
                    ),
                    seo_keywords=f"{ctx.industry}, {ctx.slug}, multi-branch commerce, lookup",
                    header_menu_json=menu,
                    homepage_blocks_json=blocks,
                    sidebar_items_json=sidebar,
                    dashboard_panels_json=panels,
                )
            )

        if (
            ctx.has_module(ModuleKey.COMMERCE)
            and int(conn.execute(select(func.count()).select_from(CategoryModel)).scalar_one()) == 0
        ):
            c1, c2 = uuid4(), uuid4()
            cat_rows = (
                [
                    (c1, "Outerwear", "outerwear"),
                    (c2, "Accessories", "accessories"),
                ]
                if is_fashion
                else (
                    [
                        (c1, "Keyboards", "keyboards"),
                        (c2, "Desk Audio", "audio"),
                    ]
                    if is_tech
                    else [(c1, "Signature", "signature"), (c2, "Bundles", "bundles")]
                )
            )
            conn.execute(
                insert(CategoryModel),
                [
                    {
                        "id": cid_val,
                        "company_id": ctx.company_id,
                        "name": cname,
                        "slug": cslug,
                        "sort_order": idx,
                    }
                    for idx, (cid_val, cname, cslug) in enumerate(cat_rows)
                ],
            )
            prods = (
                [
                    (
                        "KURO-SHL-01",
                        c1,
                        "3L Storm Anorak",
                        "Seam-taped shell",
                        24500,
                        18,
                        "/images/product-coat.svg",
                    ),
                    (
                        "KURO-ACC-04",
                        c2,
                        "Dyneema Crossbody Sling",
                        "4L ripstop pack",
                        8600,
                        40,
                        "/images/product-tote.svg",
                    ),
                ]
                if is_fashion
                else (
                    [
                        (
                            "VOLT-KB-75",
                            c1,
                            "Volt75 CNC Kit",
                            "6063 aluminum gasket board",
                            28900,
                            12,
                            "/images/product-keyboard.svg",
                        ),
                        (
                            "VOLT-DAC-01",
                            c2,
                            "Balanced Studio DAC",
                            "Dual AKM balanced DAC",
                            32000,
                            9,
                            "/images/product-dac.svg",
                        ),
                    ]
                    if is_tech
                    else [
                        (
                            f"{ctx.slug[:4].upper()}-01",
                            c1,
                            f"{ctx.name} Signature",
                            "Core item",
                            9900,
                            20,
                            "/images/product-coat.svg",
                        ),
                        (
                            f"{ctx.slug[:4].upper()}-02",
                            c2,
                            f"{ctx.name} Bundle",
                            "Starter set",
                            14900,
                            15,
                            "/images/product-tote.svg",
                        ),
                    ]
                )
            )
            conn.execute(
                insert(ProductModel),
                [
                    {
                        "id": uuid4(),
                        "company_id": ctx.company_id,
                        "branch_id": hq_id,
                        "category_id": cat_id,
                        "sku": sku,
                        "name": pname,
                        "description": desc,
                        "price_cents": price,
                        "stock_qty": stock,
                        "image_url": img_url,
                    }
                    for sku, cat_id, pname, desc, price, stock, img_url in prods
                ],
            )

        if (
            ctx.has_module(ModuleKey.HRM)
            and int(conn.execute(select(func.count()).select_from(EmployeeModel)).scalar_one()) == 0
        ):
            conn.execute(
                insert(EmployeeModel),
                [
                    {
                        "id": uuid4(),
                        "company_id": ctx.company_id,
                        "branch_id": hq_id,
                        "employee_code": "EMP-001",
                        "full_name": "Minh Le",
                        "email": f"manager@{ctx.slug}.dev",
                        "department": "Operations",
                        "job_title": "Branch Manager",
                        "monthly_salary_cents": 220000,
                    },
                    {
                        "id": uuid4(),
                        "company_id": ctx.company_id,
                        "branch_id": b2_id,
                        "employee_code": "EMP-002",
                        "full_name": "Hanh Nguyen",
                        "email": f"accountant@{ctx.slug}.dev",
                        "department": "Finance",
                        "job_title": "Senior Accountant",
                        "monthly_salary_cents": 240000,
                    },
                ],
            )

        if (
            ctx.has_module(ModuleKey.LOOKUP)
            and int(conn.execute(select(func.count()).select_from(LookupRecordModel)).scalar_one())
            == 0
        ):
            code = f"VER-{ctx.slug[:4].upper()}-2026"
            conn.execute(
                insert(LookupRecordModel).values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    record_code=code,
                    category="authenticity",
                    subject_name=f"{ctx.name} Batch #2026-04 Official Certificate",
                    status_badge="verified",
                    summary="Official warranty & batch provenance certificate.",
                    details_json={
                        "issued_by": ctx.name,
                        "warranty_valid_until": "2028-12-31",
                        "origin_branch": "HQ-HCM",
                        "compliance": "ISO-9001 Verified",
                    },
                    query_fee_cents=250,
                )
            )

        if (
            ctx.has_module(ModuleKey.BLOG)
            and int(conn.execute(select(func.count()).select_from(BlogPostModel)).scalar_one()) == 0
        ):
            blog_title = f"How {ctx.name} Connects Multi-Branch Retail, Accounting & Lookup"
            blog_excerpt = (
                "Inside our modular company workspace powered by isolated PostgreSQL "
                "schemas and automated double-entry accounting."
            )
            blog_cover = "/images/blog-hardware.svg" if is_tech else "/images/blog-retail.svg"
            conn.execute(
                insert(BlogPostModel).values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    slug="launch-multi-branch-platform",
                    title=blog_title,
                    excerpt=blog_excerpt,
                    content_md=(
                        "Every settled order automatically posts balanced debit/credit journal "
                        "entries and accrues the 1% platform fee settled on the 1st of each month."
                    ),
                    cover_image_url=blog_cover,
                    seo_title=blog_title,
                    seo_description=blog_excerpt,
                    author_name="Editorial Desk",
                    is_published=True,
                )
            )

    if ctx.has_module(ModuleKey.COMMERCE) and ctx.has_module(ModuleKey.INVENTORY):
        backfill_branch_inventory(ctx)
    backfill_seeded_visuals(ctx)
    backfill_bilingual_and_branding(ctx)


def backfill_bilingual_and_branding(ctx: CompanyContext) -> None:
    """Idempotently backfill logos, end-user sidebar defaults & en/vi translations."""
    default_storefront_sidebar = [
        {
            "id": "overview",
            "label": "Overview",
            "label_vi": "Tổng quan",
            "path": "/",
            "enabled": True,
        },
        {
            "id": "catalog",
            "label": "All Products",
            "label_vi": "Tất cả sản phẩm",
            "path": "/catalog",
            "enabled": True,
        },
        {
            "id": "lookup",
            "label": "Paid Lookup",
            "label_vi": "Tra cứu chứng thực",
            "path": "/lookup",
            "enabled": True,
        },
        {
            "id": "blog",
            "label": "Journal & Blog",
            "label_vi": "Tin tức & Blog",
            "path": "/blog",
            "enabled": True,
        },
        {
            "id": "my-portal",
            "label": "Customer Portal",
            "label_vi": "Cổng khách hàng",
            "path": "/my-portal",
            "enabled": True,
        },
    ]

    logo_by_slug = {
        "kuro-group": "/images/logo-kuro.svg",
        "volt-labs": "/images/logo-volt.svg",
    }

    if ctx.slug == "kuro-group":
        ws_translations = {
            "en": {
                "brand_name": "Kuro Retail Group",
                "tagline": "Modular fashion enterprise portal",
                "seo_title": "Kuro Retail Group — Official Storefront, Lookup & Journal",
                "seo_description": (
                    "Shop Kuro Retail Group technical outerwear, verify batch authenticity, "
                    "and read multi-branch editorial dispatches."
                ),
                "seo_keywords": "fashion, kuro-group, multi-branch commerce, authenticity lookup",
            },
            "vi": {
                "brand_name": "Tập đoàn Bán lẻ Kuro",
                "tagline": "Cổng thương mại thời trang đa chi nhánh",
                "seo_title": "Tập đoàn Bán lẻ Kuro — Cửa hàng chính hãng, Tra cứu & Tạp chí",
                "seo_description": (
                    "Mua sắm áo khoác và phụ kiện Kuro chính hãng, tra cứu chứng thực lô hàng "
                    "và theo dõi tin tức hệ thống đa chi nhánh."
                ),
                "seo_keywords": "thời trang, kuro-group, bán lẻ đa chi nhánh, tra cứu bảo hành",
            },
        }
    elif ctx.slug == "volt-labs":
        ws_translations = {
            "en": {
                "brand_name": "Volt Hardware Labs",
                "tagline": "Modular electronics enterprise portal",
                "seo_title": "Volt Hardware Labs — CNC Hardware, Serial Lookup & Journal",
                "seo_description": (
                    "Shop Volt Hardware Labs CNC keyboards and studio DACs, verify official "
                    "serial provenance, and read engineering notes."
                ),
                "seo_keywords": "electronics, volt-labs, cnc keyboards, studio dac, serial lookup",
            },
            "vi": {
                "brand_name": "Phòng thí nghiệm Phần cứng Volt",
                "tagline": "Cổng thiết bị điện tử & phần cứng CNC đa chi nhánh",
                "seo_title": (
                    "Volt Hardware Labs — Phần cứng CNC, Tra cứu Serial & Nhật ký kỹ thuật"
                ),
                "seo_description": (
                    "Khám phá bàn phím CNC và DAC phòng thu Volt chính hãng, tra cứu số serial "
                    "chứng thực và cập nhật kỹ thuật mới nhất."
                ),
                "seo_keywords": "điện tử, volt-labs, bàn phím cnc, dac phòng thu, tra cứu serial",
            },
        }
    else:
        ws_translations = {
            "en": {
                "brand_name": ctx.name,
                "tagline": f"Modular {ctx.industry} enterprise portal",
                "seo_title": f"{ctx.name} — Official Storefront, Lookup & Journal",
                "seo_description": (
                    f"Shop {ctx.name}, verify authentic serials via paid lookup, and read "
                    "official editorial updates."
                ),
                "seo_keywords": f"{ctx.industry}, {ctx.slug}, multi-branch commerce, lookup",
            },
            "vi": {
                "brand_name": ctx.name,
                "tagline": f"Cổng doanh nghiệp {ctx.industry} đa chi nhánh",
                "seo_title": f"{ctx.name} — Cửa hàng chính hãng, Tra cứu & Tin tức",
                "seo_description": (
                    f"Mua sắm tại {ctx.name}, tra cứu chứng thực sản phẩm có phí và đọc các "
                    "bài viết chính thức."
                ),
                "seo_keywords": f"{ctx.industry}, {ctx.slug}, thương mại đa chi nhánh, tra cứu",
            },
        }

    branch_backfills = [
        (
            "HQ-HCM",
            "Flagship headquarters showroom, fulfillment center, and warranty service desk.",
            {
                "en": {
                    "name": f"{ctx.name} — HQ District 1",
                    "address": "District 1 Flagship, Ho Chi Minh City",
                    "description": (
                        "Flagship headquarters showroom, fulfillment center, and warranty desk."
                    ),
                },
                "vi": {
                    "name": f"{ctx.name} — Trụ sở Quận 1",
                    "address": "Cửa hàng trung tâm Quận 1, TP. Hồ Chí Minh",
                    "description": (
                        "Trụ sở chính, phòng trưng bày trung tâm và tiếp nhận bảo hành."
                    ),
                },
            },
        ),
        (
            "BR-HN",
            "Northern regional hub handling Hanoi retail orders and express dispatch.",
            {
                "en": {
                    "name": f"{ctx.name} — Hanoi Branch",
                    "address": "Hoan Kiem Hub, Hanoi",
                    "description": (
                        "Northern regional hub handling Hanoi retail orders and express dispatch."
                    ),
                },
                "vi": {
                    "name": f"{ctx.name} — Chi nhánh Hà Nội",
                    "address": "Trung tâm Hoàn Kiếm, Hà Nội",
                    "description": (
                        "Chi nhánh khu vực miền Bắc xử lý đơn hàng bán lẻ và giao nhanh."
                    ),
                },
            },
        ),
    ]

    category_backfills = {
        "outerwear": (
            "Weather-resistant technical shells and modular urban outerwear.",
            {
                "en": {
                    "name": "Outerwear",
                    "description": "Weather-resistant technical shells and urban outerwear.",
                },
                "vi": {
                    "name": "Áo khoác ngoài",
                    "description": "Áo khoác chống thời tiết và trang phục kỹ thuật đô thị.",
                },
            },
        ),
        "accessories": (
            "Lightweight everyday carry slings, pouches, and utility accessories.",
            {
                "en": {
                    "name": "Accessories",
                    "description": "Lightweight everyday carry slings and utility accessories.",
                },
                "vi": {
                    "name": "Phụ kiện",
                    "description": "Túi đeo chéo siêu nhẹ và phụ kiện tiện ích hằng ngày.",
                },
            },
        ),
        "keyboards": (
            "Precision CNC-machined mechanical keyboards and custom switches.",
            {
                "en": {
                    "name": "Keyboards",
                    "description": "Precision CNC-machined mechanical keyboards and kits.",
                },
                "vi": {
                    "name": "Bàn phím cơ",
                    "description": "Bàn phím cơ gia công CNC chính xác và bộ kit tùy chỉnh.",
                },
            },
        ),
        "audio": (
            "Reference balanced desktop DACs and studio monitoring hardware.",
            {
                "en": {
                    "name": "Desk Audio",
                    "description": "Reference balanced desktop DACs and studio audio gear.",
                },
                "vi": {
                    "name": "Âm thanh để bàn",
                    "description": "Bộ giải mã DAC cân bằng chuẩn tham chiếu cho phòng thu.",
                },
            },
        ),
    }

    product_backfills = {
        "KURO-SHL-01": {
            "en": {
                "name": "3L Storm Anorak",
                "description": (
                    "Seam-taped 3-layer waterproof technical shell built for heavy rain."
                ),
                "seo_title": "3L Storm Anorak | Kuro Retail Group",
                "seo_description": (
                    "Waterproof 3-layer seam-taped shell jacket by Kuro Retail Group."
                ),
            },
            "vi": {
                "name": "Áo khoác Anorak chống bão 3 lớp",
                "description": "Áo khoác kỹ thuật 3 lớp ép đường may chống thấm toàn diện.",
                "seo_title": "Áo khoác Anorak chống bão 3 lớp | Tập đoàn Bán lẻ Kuro",
                "seo_description": (
                    "Áo khoác chống nước 3 lớp ép seam cao cấp từ Tập đoàn Bán lẻ Kuro."
                ),
            },
        },
        "KURO-ACC-04": {
            "en": {
                "name": "Dyneema Crossbody Sling",
                "description": "4L ultra-light ripstop everyday carry sling with magnetic buckle.",
                "seo_title": "Dyneema Crossbody Sling | Kuro Retail Group",
                "seo_description": "4L Dyneema ripstop sling bag for modular urban utility.",
            },
            "vi": {
                "name": "Túi đeo chéo Dyneema 4L",
                "description": "Túi đeo chéo vải ripstop siêu nhẹ dung tích 4L có khóa nam châm.",
                "seo_title": "Túi đeo chéo Dyneema 4L | Tập đoàn Bán lẻ Kuro",
                "seo_description": (
                    "Túi đeo chéo Dyneema bền nhẹ dành cho di chuyển đô thị hằng ngày."
                ),
            },
        },
        "VOLT-KB-75": {
            "en": {
                "name": "Volt75 CNC Kit",
                "description": "6063 aluminum gasket-mount 75% mechanical keyboard kit.",
                "seo_title": "Volt75 CNC Kit | Volt Hardware Labs",
                "seo_description": (
                    "Precision 6063 CNC aluminum gasket keyboard kit by Volt Hardware Labs."
                ),
            },
            "vi": {
                "name": "Bộ kit bàn phím CNC Volt75",
                "description": "Bộ kit bàn phím cơ 75% vỏ nhôm CNC 6063 thiết kế gasket-mount.",
                "seo_title": "Bộ kit bàn phím CNC Volt75 | Volt Hardware Labs",
                "seo_description": (
                    "Bàn phím cơ nhôm CNC 6063 chuẩn xác từ Phòng thí nghiệm Phần cứng Volt."
                ),
            },
        },
        "VOLT-DAC-01": {
            "en": {
                "name": "Balanced Studio DAC",
                "description": "Dual AKM flagship balanced desktop DAC with XLR outputs.",
                "seo_title": "Balanced Studio DAC | Volt Hardware Labs",
                "seo_description": (
                    "Dual AKM balanced studio digital-to-analog converter by Volt Hardware Labs."
                ),
            },
            "vi": {
                "name": "Bộ giải mã DAC phòng thu cân bằng",
                "description": "DAC để bàn chip AKM kép xuất âm cân bằng chuẩn XLR phòng thu.",
                "seo_title": "Bộ giải mã DAC phòng thu cân bằng | Volt Hardware Labs",
                "seo_description": (
                    "Thiết bị giải mã âm thanh cân bằng cao cấp từ Volt Hardware Labs."
                ),
            },
        },
    }

    blog_translations = {
        "en": {
            "title": f"How {ctx.name} Connects Multi-Branch Retail, Accounting & Lookup",
            "excerpt": (
                "Inside our modular company workspace powered by isolated PostgreSQL "
                "schemas and automated double-entry accounting."
            ),
            "body": (
                "Every settled order automatically posts balanced debit/credit journal "
                "entries and accrues the 1% platform fee settled on the 1st of each month."
            ),
            "seo_title": f"How {ctx.name} Connects Multi-Branch Retail, Accounting & Lookup",
            "seo_description": (
                "Inside our modular company workspace powered by isolated PostgreSQL "
                "schemas and automated double-entry accounting."
            ),
        },
        "vi": {
            "title": (
                f"Cách {ctx.name} kết nối bán lẻ đa chi nhánh, kế toán tự động & tra cứu chứng thực"
            ),
            "excerpt": (
                "Khám phá kiến trúc không gian làm việc mô-đun với schema PostgreSQL cô lập "
                "và hạch toán bút toán kép tự động."
            ),
            "body": (
                "Mỗi đơn hàng thanh toán thành công tự động ghi nhận bút toán Nợ/Có cân đối "
                "và trích lập phí nền tảng 1% quyết toán vào ngày mùng 1 hằng tháng."
            ),
            "seo_title": (
                f"Cách {ctx.name} kết nối bán lẻ đa chi nhánh, kế toán & tra cứu chứng thực"
            ),
            "seo_description": (
                "Kiến trúc không gian làm việc mô-đun với PostgreSQL cô lập và kế toán tự động."
            ),
        },
    }

    lookup_code = f"VER-{ctx.slug[:4].upper()}-2026"
    lookup_desc = (
        "Full provenance dossier covering manufacturing batch inspection, "
        "authorized branch origin, and 24-month official warranty coverage."
    )
    lookup_translations = {
        "en": {
            "subject_name": f"{ctx.name} Batch #2026-04 Official Certificate",
            "summary": "Official warranty & batch provenance certificate.",
            "description": lookup_desc,
        },
        "vi": {
            "subject_name": f"Chứng nhận lô hàng chính hãng #2026-04 — {ctx.name}",
            "summary": "Chứng chỉ bảo hành chính hãng & truy xuất nguồn gốc lô hàng.",
            "description": (
                "Hồ sơ nguồn gốc đầy đủ gồm kiểm định lô sản xuất, chi nhánh phân phối "
                "ủy quyền và chế độ bảo hành chính hãng 24 tháng."
            ),
        },
    }

    with company_session(ctx) as conn:
        if ctx.slug in logo_by_slug:
            conn.execute(
                update(WorkspaceUiConfigModel)
                .where(
                    WorkspaceUiConfigModel.company_id == ctx.company_id,
                    WorkspaceUiConfigModel.logo_url.is_(None),
                )
                .values(logo_url=logo_by_slug[ctx.slug])
            )
        conn.execute(
            update(WorkspaceUiConfigModel)
            .where(
                WorkspaceUiConfigModel.company_id == ctx.company_id,
                WorkspaceUiConfigModel.storefront_sidebar_json == [],
            )
            .values(storefront_sidebar_json=default_storefront_sidebar)
        )
        conn.execute(
            update(WorkspaceUiConfigModel)
            .where(
                WorkspaceUiConfigModel.company_id == ctx.company_id,
                WorkspaceUiConfigModel.translations_json == {},
            )
            .values(translations_json=ws_translations)
        )

        for bcode, bdesc, btrans in branch_backfills:
            conn.execute(
                update(BranchModel)
                .where(
                    BranchModel.code == bcode,
                    or_(BranchModel.description.is_(None), BranchModel.description == ""),
                )
                .values(description=bdesc)
            )
            conn.execute(
                update(BranchModel)
                .where(
                    BranchModel.code == bcode,
                    BranchModel.translations_json == {},
                )
                .values(translations_json=btrans)
            )

        if ctx.has_module(ModuleKey.COMMERCE):
            for cslug, (cdesc, ctrans) in category_backfills.items():
                conn.execute(
                    update(CategoryModel)
                    .where(
                        CategoryModel.slug == cslug,
                        or_(CategoryModel.description.is_(None), CategoryModel.description == ""),
                    )
                    .values(description=cdesc)
                )
                conn.execute(
                    update(CategoryModel)
                    .where(
                        CategoryModel.slug == cslug,
                        CategoryModel.translations_json == {},
                    )
                    .values(translations_json=ctrans)
                )

            for sku, ptrans in product_backfills.items():
                conn.execute(
                    update(ProductModel)
                    .where(
                        func.upper(ProductModel.sku) == sku,
                        ProductModel.translations_json == {},
                    )
                    .values(translations_json=ptrans)
                )

        if ctx.has_module(ModuleKey.BLOG):
            conn.execute(
                update(BlogPostModel)
                .where(
                    BlogPostModel.slug == "launch-multi-branch-platform",
                    BlogPostModel.translations_json == {},
                )
                .values(translations_json=blog_translations)
            )

        if ctx.has_module(ModuleKey.LOOKUP):
            conn.execute(
                update(LookupRecordModel)
                .where(
                    func.upper(LookupRecordModel.record_code) == lookup_code,
                    or_(
                        LookupRecordModel.description.is_(None),
                        LookupRecordModel.description == "",
                    ),
                )
                .values(description=lookup_desc)
            )
            conn.execute(
                update(LookupRecordModel)
                .where(
                    func.upper(LookupRecordModel.record_code) == lookup_code,
                    LookupRecordModel.translations_json == {},
                )
                .values(translations_json=lookup_translations)
            )


def backfill_seeded_visuals(ctx: CompanyContext) -> None:
    """Idempotently backfill local /images/*.svg visuals for seeded products and blog posts."""
    sku_visuals: dict[str, str] = {
        "KURO-SHL-01": "/images/product-coat.svg",
        "KURO-ACC-04": "/images/product-tote.svg",
        "VOLT-KB-75": "/images/product-keyboard.svg",
        "VOLT-DAC-01": "/images/product-dac.svg",
    }
    blog_cover = (
        "/images/blog-hardware.svg" if ctx.industry == "electronics" else "/images/blog-retail.svg"
    )
    with company_session(ctx) as conn:
        if ctx.has_module(ModuleKey.COMMERCE):
            for sku, img_path in sku_visuals.items():
                conn.execute(
                    update(ProductModel)
                    .where(
                        func.upper(ProductModel.sku) == sku,
                        or_(ProductModel.image_url.is_(None), ProductModel.image_url == ""),
                    )
                    .values(image_url=img_path)
                )
        if ctx.has_module(ModuleKey.BLOG):
            if ctx.slug in {"kuro-group", "volt-labs"}:
                conn.execute(
                    update(BlogPostModel)
                    .where(
                        or_(
                            BlogPostModel.cover_image_url.is_(None),
                            BlogPostModel.cover_image_url == "",
                        )
                    )
                    .values(cover_image_url=blog_cover)
                )
            else:
                conn.execute(
                    update(BlogPostModel)
                    .where(
                        BlogPostModel.slug == "launch-multi-branch-platform",
                        or_(
                            BlogPostModel.cover_image_url.is_(None),
                            BlogPostModel.cover_image_url == "",
                        ),
                    )
                    .values(cover_image_url=blog_cover)
                )


def backfill_branch_inventory(ctx: CompanyContext) -> None:
    """Idempotently backfill branch_inventory for products without any branch stock rows."""
    with company_session(ctx) as conn:
        default_hq_branch_id = conn.execute(
            select(BranchModel.id)
            .order_by(
                BranchModel.is_active.desc(),
                BranchModel.is_headquarters.desc(),
                BranchModel.created_at.asc(),
            )
            .limit(1)
        ).scalar_one_or_none()
        if default_hq_branch_id is None:
            return
        has_inventory = exists(select(1).where(BranchInventoryModel.product_id == ProductModel.id))
        missing_products = (
            conn.execute(
                select(
                    ProductModel.id,
                    ProductModel.branch_id,
                    ProductModel.stock_qty,
                ).where(~has_inventory)
            )
            .mappings()
            .all()
        )
        for prod in missing_products:
            target_branch_id = prod["branch_id"] or default_hq_branch_id
            conn.execute(
                pg_insert(BranchInventoryModel)
                .values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    branch_id=target_branch_id,
                    product_id=prod["id"],
                    stock_qty=int(prod["stock_qty"]),
                )
                .on_conflict_do_nothing(index_elements=["branch_id", "product_id"])
            )


def bootstrap_and_seed() -> None:
    # Serialize startup migrations & idempotent seeding across multi-worker processes
    with owner_advisory_lock(SCHEMA_BOOTSTRAP_ADVISORY_LOCK, blocking=True, reentrant=True):
        _bootstrap_and_seed_locked()


def _bootstrap_and_seed_locked() -> None:
    # Idempotently run control-plane & all existing company schema migrations (active & suspended)
    run_all_migrations(acquire_lock=False)

    plans_public.seed_default_plans()
    plans_public.seed_default_modules()

    demo_company_specs: tuple[tuple[str, str, str, str, str, tuple[str, ...]], ...] = (
        (
            "kuro-group",
            "Kuro Retail Group",
            "fashion",
            "owner@kuro.dev",
            PlanCode.ENTERPRISE.value,
            (
                ModuleKey.BLOG.value,
                ModuleKey.COMMERCE.value,
                ModuleKey.INVENTORY.value,
                ModuleKey.ACCOUNTING.value,
                ModuleKey.HRM.value,
                ModuleKey.LOOKUP.value,
                ModuleKey.ASYNC_JOBS.value,
            ),
        ),
        (
            "volt-labs",
            "Volt Hardware Labs",
            "electronics",
            "owner@volt.dev",
            PlanCode.GROWTH.value,
            (
                ModuleKey.BLOG.value,
                ModuleKey.COMMERCE.value,
                ModuleKey.INVENTORY.value,
                ModuleKey.ACCOUNTING.value,
                ModuleKey.LOOKUP.value,
                ModuleKey.ASYNC_JOBS.value,
            ),
        ),
    )

    seeded_companies: dict[str, CompanyContext] = {}
    for slug, name, industry, owner_email, plan_code, target_modules in demo_company_specs:
        created_fresh = False
        ctx = companies_public.get_company_by_slug(slug)
        if ctx is None:
            ctx = companies_public.create_company_with_schema(
                slug=slug,
                name=name,
                industry=industry,
                owner_email=owner_email,
                plan_code=plan_code,
            )
            created_fresh = True
        with admin_transaction() as conn:
            existing_mod_count = int(
                conn.execute(
                    select(func.count())
                    .select_from(CompanyModuleSubscriptionModel)
                    .where(CompanyModuleSubscriptionModel.company_id == ctx.company_id)
                ).scalar_one()
            )
        if created_fresh or existing_mod_count == 0:
            for mod_code in target_modules:
                companies_public.subscribe_module(ctx, mod_code)
        refreshed_ctx = companies_public.get_company_by_slug(slug)
        if refreshed_ctx is not None:
            ctx = refreshed_ctx
        initialize_company_workspace(ctx)
        seeded_companies[slug] = ctx

    # Idempotently backfill Chart of Accounts & branch inventory for all other active companies
    all_companies = companies_public.list_companies_with_subscriptions()
    for comp in all_companies:
        if str(comp["status"]) != "active" or str(comp["slug"]) in seeded_companies:
            continue
        existing_ctx = CompanyContext(
            company_id=UUID(str(comp["id"])),
            slug=str(comp["slug"]),
            name=str(comp["name"]),
            industry=str(comp["industry"]),
            schema_name=str(comp["schema_name"]),
            plan_code=str(comp["plan_code"]),
            max_branches=int(comp["max_branches"]),
            enabled_modules=frozenset(ModuleKey(m) for m in (comp["enabled_modules"] or [])),
            owner_email=str(comp["owner_email"]),
        )
        if existing_ctx.has_module(ModuleKey.ACCOUNTING):
            accounting_public.ensure_default_chart_of_accounts(existing_ctx)
        if existing_ctx.has_module(ModuleKey.COMMERCE) and existing_ctx.has_module(
            ModuleKey.INVENTORY
        ):
            backfill_branch_inventory(existing_ctx)

    demo_users: list[tuple[str, str, str, bool, list[tuple[str, Role]]]] = [
        ("platform@nexus.dev", "DemoPass123!", "Doanh Su (Platform Operator)", True, []),
        ("ops@nexus.dev", "DemoPass123!", "Linh Pham (Platform SRE)", True, []),
        (
            "owner@kuro.dev",
            "DemoPass123!",
            "Minh Le (Kuro Company Owner)",
            False,
            [("kuro-group", Role.COMPANY_OWNER)],
        ),
        (
            "accountant@kuro.dev",
            "DemoPass123!",
            "Hanh Nguyen (Chief Accountant)",
            False,
            [("kuro-group", Role.ACCOUNTANT)],
        ),
        (
            "owner@volt.dev",
            "DemoPass123!",
            "Khoa Vo (Volt Company Owner)",
            False,
            [("volt-labs", Role.COMPANY_OWNER)],
        ),
        (
            "seller@kuro.dev",
            "DemoPass123!",
            "Linh Pham (Branch Seller)",
            False,
            [("kuro-group", Role.SELLER)],
        ),
    ]

    with admin_transaction() as conn:
        seeded_user_ids: dict[str, UUID] = {}
        for email, plain_pw, full_name, is_plat, memberships in demo_users:
            existing_uid = conn.execute(
                select(UserModel.id).where(func.lower(UserModel.email) == func.lower(email))
            ).scalar_one_or_none()
            if existing_uid is not None:
                uid = existing_uid
            else:
                uid = uuid4()
                conn.execute(
                    insert(UserModel).values(
                        id=uid,
                        email=email,
                        full_name=full_name,
                        password_hash=hash_password(plain_pw),
                        is_platform_admin=is_plat,
                    )
                )
            seeded_user_ids[email] = uid
            for cslug, role in memberships:
                c_ctx = seeded_companies.get(cslug)
                if c_ctx:
                    conn.execute(
                        pg_insert(CompanyMembershipModel)
                        .values(
                            id=uuid4(),
                            user_id=uid,
                            company_id=c_ctx.company_id,
                            role=role.value,
                        )
                        .on_conflict_do_nothing(index_elements=["user_id", "company_id"])
                    )

        # Idempotently seed 1 initial platform ops welcome message
        plat_uid = seeded_user_ids.get("platform@nexus.dev")
        if (
            plat_uid is not None
            and int(
                conn.execute(select(func.count()).select_from(PlatformMessageModel)).scalar_one()
            )
            == 0
        ):
            conn.execute(
                insert(PlatformMessageModel).values(
                    id=uuid4(),
                    room_key="ops-general",
                    sender_user_id=plat_uid,
                    sender_email="platform@nexus.dev",
                    sender_name="Doanh Su (Platform Operator)",
                    recipient_user_id=None,
                    body=(
                        "Welcome to Nexus Platform Operations Chat. Coordinate incident "
                        "investigations and support Kanban handoffs here."
                    ),
                )
            )

        # Idempotently seed 1 initial support ticket for kuro-group
        kuro_ctx = seeded_companies.get("kuro-group")
        kuro_owner_uid = seeded_user_ids.get("owner@kuro.dev")
        if (
            kuro_ctx is not None
            and kuro_owner_uid is not None
            and int(conn.execute(select(func.count()).select_from(SupportTicketModel)).scalar_one())
            == 0
        ):
            seed_ticket_id = uuid4()
            seed_desc = (
                "Intermittent delay observed on HQ District 1 order confirmation webhooks "
                "during peak afternoon flash sales. Requesting platform trace review."
            )
            conn.execute(
                insert(SupportTicketModel).values(
                    id=seed_ticket_id,
                    ticket_number="TKT-KURO01",
                    company_id=kuro_ctx.company_id,
                    company_slug=kuro_ctx.slug,
                    company_name=kuro_ctx.name,
                    created_by_user_id=kuro_owner_uid,
                    created_by_email="owner@kuro.dev",
                    subject="Investigate peak-hour webhook latency on HQ commerce orders",
                    description=seed_desc,
                    category="investigation",
                    priority="high",
                    module_code="commerce",
                    status="new",
                )
            )
            conn.execute(
                insert(SupportTicketMessageModel).values(
                    id=uuid4(),
                    ticket_id=seed_ticket_id,
                    sender_realm="tenant",
                    sender_user_id=kuro_owner_uid,
                    sender_email="owner@kuro.dev",
                    sender_name="Minh Le (Kuro Company Owner)",
                    body=seed_desc,
                )
            )

    # Idempotently seed 4 realistic Kanban tasks on kuro-group
    kuro_ctx = seeded_companies.get("kuro-group")
    if kuro_ctx is not None:
        owner_uid = seeded_user_ids.get("owner@kuro.dev")
        accountant_uid = seeded_user_ids.get("accountant@kuro.dev")
        seller_uid = seeded_user_ids.get("seller@kuro.dev")
        with company_session(kuro_ctx) as conn:
            kanban_count = int(
                conn.execute(select(func.count()).select_from(KanbanTaskModel)).scalar_one()
            )
            if kanban_count == 0:
                branch_rows = (
                    conn.execute(
                        select(BranchModel.id, BranchModel.code).order_by(
                            BranchModel.is_headquarters.desc(),
                            BranchModel.created_at.asc(),
                        )
                    )
                    .mappings()
                    .all()
                )
                branch_by_code = {str(r["code"]): UUID(str(r["id"])) for r in branch_rows}
                hq_branch_id = branch_by_code.get("HQ-HCM") or (
                    UUID(str(branch_rows[0]["id"])) if branch_rows else None
                )
                hn_branch_id = branch_by_code.get("BR-HN") or hq_branch_id
                seed_tasks = [
                    (
                        "TSK-KURO01",
                        "Prepare Season 04 flagship inventory count",
                        (
                            "Coordinate barcode cycle count across outerwear and accessories "
                            "racks prior to weekend flash drop."
                        ),
                        "todo",
                        "high",
                        hq_branch_id,
                        owner_uid,
                        "Minh Le (Kuro Company Owner)",
                        "owner@kuro.dev",
                        "2026-12-20",
                        ["inventory", "hq"],
                        0,
                    ),
                    (
                        "TSK-KURO02",
                        "Audit monthly 1% GMV commission reconciliation",
                        (
                            "Verify settled order journal entries against the 1% platform "
                            "billing statement before closing the accounting period."
                        ),
                        "in_progress",
                        "urgent",
                        hq_branch_id,
                        accountant_uid,
                        "Hanh Nguyen (Chief Accountant)",
                        "accountant@kuro.dev",
                        "2026-12-22",
                        ["finance", "billing"],
                        0,
                    ),
                    (
                        "TSK-KURO03",
                        "Review Hanoi branch express dispatch SOP",
                        (
                            "Standardize same-day courier handover checklist and serial "
                            "authenticity label scans for northern orders."
                        ),
                        "in_review",
                        "medium",
                        hn_branch_id,
                        seller_uid,
                        "Linh Pham (Branch Seller)",
                        "seller@kuro.dev",
                        "2026-12-24",
                        ["operations", "hanoi"],
                        0,
                    ),
                    (
                        "TSK-KURO04",
                        "Publish bilingual Vietnamese storefront banners",
                        (
                            "Finalized en/vi translations for hero copy, navigation sidebar, "
                            "and Season 04 lookbook cards."
                        ),
                        "done",
                        "low",
                        hq_branch_id,
                        owner_uid,
                        "Minh Le (Kuro Company Owner)",
                        "owner@kuro.dev",
                        "2026-12-10",
                        ["storefront", "i18n"],
                        0,
                    ),
                ]
                conn.execute(
                    insert(KanbanTaskModel),
                    [
                        {
                            "id": uuid4(),
                            "company_id": kuro_ctx.company_id,
                            "branch_id": bid,
                            "task_number": tnum,
                            "title": title,
                            "description": desc,
                            "status": status_val,
                            "priority": pri_val,
                            "assignee_user_id": auid,
                            "assignee_name": aname,
                            "assignee_email": aemail,
                            "due_date": due,
                            "tags_json": tags,
                            "position": pos,
                            "version_lock": 1,
                            "created_by_email": "owner@kuro.dev",
                        }
                        for (
                            tnum,
                            title,
                            desc,
                            status_val,
                            pri_val,
                            bid,
                            auid,
                            aname,
                            aemail,
                            due,
                            tags,
                            pos,
                        ) in seed_tasks
                    ],
                )


if __name__ == "__main__":
    bootstrap_and_seed()
    print("Seeded Modular SaaS Platform + Plans + 2 Companies + Branches + Modules + RBAC users.")
