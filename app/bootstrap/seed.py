from __future__ import annotations

import json
from uuid import UUID, uuid4

from sqlalchemy import text

from app.modules.accounting.infrastructure.repository import SqlAlchemyAccountingRepository
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.shared_kernel.domain.constants import ModuleKey, PlanCode, Role
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.migrations import run_all_migrations
from app.shared_kernel.infrastructure.db.session import admin_transaction, company_session
from app.shared_kernel.infrastructure.security.jwt_service import hash_password


def initialize_company_workspace(ctx: CompanyContext) -> None:
    """Seeds core workspace + only the modules currently enabled for the company."""
    if ctx.has_module(ModuleKey.ACCOUNTING):
        SqlAlchemyAccountingRepository().seed_chart_of_accounts(ctx)

    is_fashion = ctx.industry == "fashion"
    is_tech = ctx.industry == "electronics"
    accent = "#C2410C" if is_fashion else ("#1D4ED8" if is_tech else "#0F766E")

    with company_session(ctx) as conn:
        hq_id = uuid4()
        b2_id = uuid4()
        if int(conn.execute(text("SELECT COUNT(*) FROM branches")).scalar_one()) == 0:
            conn.execute(
                text(
                    "INSERT INTO branches (id, company_id, code, name, city, address, "
                    "manager_name, is_headquarters) VALUES "
                    "(:id1, :cid, 'HQ-HCM', :n1, 'Ho Chi Minh City', 'District 1 Flagship', "
                    "'Minh Le', TRUE), "
                    "(:id2, :cid, 'BR-HN', :n2, 'Hanoi', 'Hoan Kiem Hub', 'Lan Tran', FALSE)"
                ),
                {
                    "id1": hq_id,
                    "id2": b2_id,
                    "cid": ctx.company_id,
                    "n1": f"{ctx.name} — HQ District 1",
                    "n2": f"{ctx.name} — Hanoi Branch",
                },
            )
        else:
            row = conn.execute(
                text("SELECT id FROM branches ORDER BY is_headquarters DESC LIMIT 1")
            ).first()
            hq_id = UUID(str(row[0])) if row else hq_id

        if int(conn.execute(text("SELECT COUNT(*) FROM workspace_ui_configs")).scalar_one()) == 0:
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
                text(
                    "INSERT INTO workspace_ui_configs (id, company_id, brand_name, tagline, "
                    "accent_color, surface_theme, seo_title, seo_description, seo_keywords, "
                    "header_menu_json, homepage_blocks_json, sidebar_items_json, "
                    "dashboard_panels_json) VALUES (:id, :cid, :b, :tag, :acc, 'light', :st, :sd, "
                    ":sk, CAST(:m AS jsonb), CAST(:blk AS jsonb), CAST(:sb AS jsonb), "
                    "CAST(:pan AS jsonb))"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "b": ctx.name,
                    "tag": f"Modular {ctx.industry} enterprise portal",
                    "acc": accent,
                    "st": f"{ctx.name} — Official Storefront, Lookup & Journal",
                    "sd": (
                        f"Shop {ctx.name}, verify authentic serials via paid lookup, and read "
                        "official editorial updates."
                    ),
                    "sk": f"{ctx.industry}, {ctx.slug}, multi-branch commerce, lookup",
                    "m": json.dumps(menu),
                    "blk": json.dumps(blocks),
                    "sb": json.dumps(sidebar),
                    "pan": json.dumps(panels),
                },
            )

        if (
            ctx.has_module(ModuleKey.COMMERCE)
            and int(conn.execute(text("SELECT COUNT(*) FROM categories")).scalar_one()) == 0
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
            for idx, (cid_val, cname, cslug) in enumerate(cat_rows):
                conn.execute(
                    text(
                        "INSERT INTO categories (id, company_id, name, slug, sort_order) "
                        "VALUES (:id, :cid, :n, :s, :o)"
                    ),
                    {"id": cid_val, "cid": ctx.company_id, "n": cname, "s": cslug, "o": idx},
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
            for sku, cat_id, pname, desc, price, stock, img_url in prods:
                conn.execute(
                    text(
                        "INSERT INTO products (id, company_id, branch_id, category_id, sku, name, "
                        "description, price_cents, stock_qty, image_url) "
                        "VALUES (:id, :cid, :bid, :catid, :sku, :n, :d, :p, :s, :img)"
                    ),
                    {
                        "id": uuid4(),
                        "cid": ctx.company_id,
                        "bid": hq_id,
                        "catid": cat_id,
                        "sku": sku,
                        "n": pname,
                        "d": desc,
                        "p": price,
                        "s": stock,
                        "img": img_url,
                    },
                )

        if (
            ctx.has_module(ModuleKey.HRM)
            and int(conn.execute(text("SELECT COUNT(*) FROM employees")).scalar_one()) == 0
        ):
            conn.execute(
                text(
                    "INSERT INTO employees (id, company_id, branch_id, employee_code, full_name, "
                    "email, department, job_title, monthly_salary_cents) VALUES "
                    "(:id1, :cid, :b1, 'EMP-001', 'Minh Le', :e1, 'Operations', 'Branch Manager', "
                    "220000), "
                    "(:id2, :cid, :b2, 'EMP-002', 'Hanh Nguyen', :e2, 'Finance', "
                    "'Senior Accountant', 240000)"
                ),
                {
                    "id1": uuid4(),
                    "id2": uuid4(),
                    "cid": ctx.company_id,
                    "b1": hq_id,
                    "b2": b2_id,
                    "e1": f"manager@{ctx.slug}.dev",
                    "e2": f"accountant@{ctx.slug}.dev",
                },
            )

        if (
            ctx.has_module(ModuleKey.LOOKUP)
            and int(conn.execute(text("SELECT COUNT(*) FROM lookup_records")).scalar_one()) == 0
        ):
            code = f"VER-{ctx.slug[:4].upper()}-2026"
            conn.execute(
                text(
                    "INSERT INTO lookup_records (id, company_id, record_code, category, "
                    "subject_name, status_badge, summary, details_json, query_fee_cents) VALUES "
                    "(:id, :cid, :code, 'authenticity', :subj, 'verified', "
                    "'Official warranty & batch provenance certificate.', CAST(:det AS jsonb), 250)"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "code": code,
                    "subj": f"{ctx.name} Batch #2026-04 Official Certificate",
                    "det": json.dumps(
                        {
                            "issued_by": ctx.name,
                            "warranty_valid_until": "2028-12-31",
                            "origin_branch": "HQ-HCM",
                            "compliance": "ISO-9001 Verified",
                        }
                    ),
                },
            )

        if (
            ctx.has_module(ModuleKey.BLOG)
            and int(conn.execute(text("SELECT COUNT(*) FROM blog_posts")).scalar_one()) == 0
        ):
            blog_title = f"How {ctx.name} Connects Multi-Branch Retail, Accounting & Lookup"
            blog_excerpt = (
                "Inside our modular company workspace powered by isolated PostgreSQL "
                "schemas and automated double-entry accounting."
            )
            blog_cover = "/images/blog-hardware.svg" if is_tech else "/images/blog-retail.svg"
            conn.execute(
                text(
                    "INSERT INTO blog_posts (id, company_id, slug, title, excerpt, content_md, "
                    "cover_image_url, seo_title, seo_description, author_name, is_published) "
                    "VALUES (:id, :cid, 'launch-multi-branch-platform', :title, :exc, :md, "
                    ":cover, :stitle, :sdesc, 'Editorial Desk', TRUE)"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "title": blog_title,
                    "exc": blog_excerpt,
                    "cover": blog_cover,
                    "stitle": blog_title,
                    "sdesc": blog_excerpt,
                    "md": (
                        "Every settled order automatically posts balanced debit/credit journal "
                        "entries and accrues the 1% platform fee settled on the 1st of each month."
                    ),
                },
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
                text(
                    "UPDATE workspace_ui_configs SET logo_url = :logo "
                    "WHERE company_id = :cid AND logo_url IS NULL"
                ),
                {"logo": logo_by_slug[ctx.slug], "cid": ctx.company_id},
            )
        conn.execute(
            text(
                "UPDATE workspace_ui_configs "
                "SET storefront_sidebar_json = CAST(:sf_sb AS jsonb) "
                "WHERE company_id = :cid AND storefront_sidebar_json = '[]'::jsonb"
            ),
            {"sf_sb": json.dumps(default_storefront_sidebar), "cid": ctx.company_id},
        )
        conn.execute(
            text(
                "UPDATE workspace_ui_configs "
                "SET translations_json = CAST(:tr AS jsonb) "
                "WHERE company_id = :cid AND translations_json = '{}'::jsonb"
            ),
            {"tr": json.dumps(ws_translations), "cid": ctx.company_id},
        )

        for bcode, bdesc, btrans in branch_backfills:
            conn.execute(
                text(
                    "UPDATE branches SET description = :desc "
                    "WHERE code = :code AND (description IS NULL OR description = '')"
                ),
                {"desc": bdesc, "code": bcode},
            )
            conn.execute(
                text(
                    "UPDATE branches SET translations_json = CAST(:tr AS jsonb) "
                    "WHERE code = :code AND translations_json = '{}'::jsonb"
                ),
                {"tr": json.dumps(btrans), "code": bcode},
            )

        if ctx.has_module(ModuleKey.COMMERCE):
            for cslug, (cdesc, ctrans) in category_backfills.items():
                conn.execute(
                    text(
                        "UPDATE categories SET description = :desc "
                        "WHERE slug = :slug AND (description IS NULL OR description = '')"
                    ),
                    {"desc": cdesc, "slug": cslug},
                )
                conn.execute(
                    text(
                        "UPDATE categories SET translations_json = CAST(:tr AS jsonb) "
                        "WHERE slug = :slug AND translations_json = '{}'::jsonb"
                    ),
                    {"tr": json.dumps(ctrans), "slug": cslug},
                )

            for sku, ptrans in product_backfills.items():
                conn.execute(
                    text(
                        "UPDATE products SET translations_json = CAST(:tr AS jsonb) "
                        "WHERE upper(sku) = :sku AND translations_json = '{}'::jsonb"
                    ),
                    {"tr": json.dumps(ptrans), "sku": sku},
                )

        if ctx.has_module(ModuleKey.BLOG):
            conn.execute(
                text(
                    "UPDATE blog_posts SET translations_json = CAST(:tr AS jsonb) "
                    "WHERE slug = 'launch-multi-branch-platform' "
                    "AND translations_json = '{}'::jsonb"
                ),
                {"tr": json.dumps(blog_translations)},
            )

        if ctx.has_module(ModuleKey.LOOKUP):
            conn.execute(
                text(
                    "UPDATE lookup_records SET description = :desc "
                    "WHERE upper(record_code) = :code AND (description IS NULL OR description = '')"
                ),
                {"desc": lookup_desc, "code": lookup_code},
            )
            conn.execute(
                text(
                    "UPDATE lookup_records SET translations_json = CAST(:tr AS jsonb) "
                    "WHERE upper(record_code) = :code AND translations_json = '{}'::jsonb"
                ),
                {"tr": json.dumps(lookup_translations), "code": lookup_code},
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
                    text(
                        "UPDATE products SET image_url = :img "
                        "WHERE upper(sku) = :sku AND (image_url IS NULL OR image_url = '')"
                    ),
                    {"img": img_path, "sku": sku},
                )
        if ctx.has_module(ModuleKey.BLOG):
            if ctx.slug in {"kuro-group", "volt-labs"}:
                conn.execute(
                    text(
                        "UPDATE blog_posts SET cover_image_url = :cover "
                        "WHERE cover_image_url IS NULL OR cover_image_url = ''"
                    ),
                    {"cover": blog_cover},
                )
            else:
                conn.execute(
                    text(
                        "UPDATE blog_posts SET cover_image_url = :cover "
                        "WHERE slug = 'launch-multi-branch-platform' "
                        "AND (cover_image_url IS NULL OR cover_image_url = '')"
                    ),
                    {"cover": blog_cover},
                )


def backfill_branch_inventory(ctx: CompanyContext) -> None:
    """Idempotently backfill branch_inventory for products without any branch stock rows."""
    with company_session(ctx) as conn:
        default_branch_row = conn.execute(
            text(
                "SELECT id FROM branches "
                "ORDER BY is_active DESC, is_headquarters DESC, created_at ASC LIMIT 1"
            )
        ).first()
        if not default_branch_row:
            return
        default_hq_branch_id = UUID(str(default_branch_row[0]))
        missing_products = (
            conn.execute(
                text(
                    "SELECT p.id, p.branch_id, p.stock_qty "
                    "FROM products p "
                    "WHERE NOT EXISTS ("
                    "    SELECT 1 FROM branch_inventory bi WHERE bi.product_id = p.id"
                    ")"
                )
            )
            .mappings()
            .all()
        )
        for prod in missing_products:
            target_branch_id = prod["branch_id"] or default_hq_branch_id
            conn.execute(
                text(
                    "INSERT INTO branch_inventory "
                    "(id, company_id, branch_id, product_id, stock_qty) "
                    "VALUES (:id, :cid, :bid, :pid, :qty) "
                    "ON CONFLICT (branch_id, product_id) DO NOTHING"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "bid": target_branch_id,
                    "pid": prod["id"],
                    "qty": int(prod["stock_qty"]),
                },
            )


def bootstrap_and_seed() -> None:
    # Idempotently run control-plane & all existing company schema migrations (active & suspended)
    run_all_migrations()

    plan_repo = SqlAlchemyPlanRepository()
    plan_repo.seed_default_plans()
    plan_repo.seed_default_modules()
    comp_repo = SqlAlchemyCompanyRepository()
    acct_repo = SqlAlchemyAccountingRepository()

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
        try:
            ctx = comp_repo.get_active_company_by_slug(slug)
        except Exception:
            ctx = comp_repo.create_company_with_schema(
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
                    text(
                        "SELECT COUNT(*) FROM public.company_module_subscriptions "
                        "WHERE company_id = :cid"
                    ),
                    {"cid": ctx.company_id},
                ).scalar_one()
            )
        if created_fresh or existing_mod_count == 0:
            for mod_code in target_modules:
                comp_repo.subscribe_module(ctx, mod_code)
        ctx = comp_repo.get_active_company_by_slug(slug)
        initialize_company_workspace(ctx)
        seeded_companies[slug] = ctx

    # Idempotently backfill Chart of Accounts & branch inventory for all other active companies
    all_companies = comp_repo.list_companies()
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
            acct_repo.seed_chart_of_accounts(existing_ctx)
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
            row = (
                conn.execute(
                    text("SELECT id FROM public.users WHERE lower(email) = lower(:email)"),
                    {"email": email},
                )
                .mappings()
                .first()
            )
            if row:
                uid = UUID(str(row["id"]))
            else:
                uid = uuid4()
                conn.execute(
                    text(
                        "INSERT INTO public.users (id, email, full_name, password_hash, "
                        "is_platform_admin) VALUES (:id, :e, :f, :p, :pa)"
                    ),
                    {
                        "id": uid,
                        "e": email,
                        "f": full_name,
                        "p": hash_password(plain_pw),
                        "pa": is_plat,
                    },
                )
            seeded_user_ids[email] = uid
            for cslug, role in memberships:
                c_ctx = seeded_companies.get(cslug)
                if c_ctx:
                    conn.execute(
                        text(
                            "INSERT INTO public.company_memberships "
                            "(id, user_id, company_id, role) "
                            "VALUES (:id, :uid, :cid, :role) "
                            "ON CONFLICT (user_id, company_id) DO NOTHING"
                        ),
                        {"id": uuid4(), "uid": uid, "cid": c_ctx.company_id, "role": role.value},
                    )

        # Idempotently seed 1 initial platform ops welcome message
        plat_uid = seeded_user_ids.get("platform@nexus.dev")
        if (
            plat_uid is not None
            and int(
                conn.execute(text("SELECT COUNT(*) FROM public.platform_messages")).scalar_one()
            )
            == 0
        ):
            conn.execute(
                text(
                    "INSERT INTO public.platform_messages "
                    "(id, room_key, sender_user_id, sender_email, sender_name, "
                    "recipient_user_id, body) "
                    "VALUES (:id, 'ops-general', :uid, 'platform@nexus.dev', "
                    "'Doanh Su (Platform Operator)', NULL, :body)"
                ),
                {
                    "id": uuid4(),
                    "uid": plat_uid,
                    "body": (
                        "Welcome to Nexus Platform Operations Chat. Coordinate incident "
                        "investigations and support Kanban handoffs here."
                    ),
                },
            )

        # Idempotently seed 1 initial support ticket for kuro-group
        kuro_ctx = seeded_companies.get("kuro-group")
        kuro_owner_uid = seeded_user_ids.get("owner@kuro.dev")
        if (
            kuro_ctx is not None
            and kuro_owner_uid is not None
            and int(conn.execute(text("SELECT COUNT(*) FROM public.support_tickets")).scalar_one())
            == 0
        ):
            seed_ticket_id = uuid4()
            seed_desc = (
                "Intermittent delay observed on HQ District 1 order confirmation webhooks "
                "during peak afternoon flash sales. Requesting platform trace review."
            )
            conn.execute(
                text(
                    "INSERT INTO public.support_tickets "
                    "(id, ticket_number, company_id, company_slug, company_name, "
                    "created_by_user_id, created_by_email, subject, description, "
                    "category, priority, module_code, status) "
                    "VALUES (:id, 'TKT-KURO01', :cid, :cslug, :cname, :uid, "
                    "'owner@kuro.dev', :subj, :desc, 'investigation', 'high', 'commerce', 'new')"
                ),
                {
                    "id": seed_ticket_id,
                    "cid": kuro_ctx.company_id,
                    "cslug": kuro_ctx.slug,
                    "cname": kuro_ctx.name,
                    "uid": kuro_owner_uid,
                    "subj": "Investigate peak-hour webhook latency on HQ commerce orders",
                    "desc": seed_desc,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO public.support_ticket_messages "
                    "(id, ticket_id, sender_realm, sender_user_id, sender_email, "
                    "sender_name, body) "
                    "VALUES (:id, :tid, 'tenant', :uid, 'owner@kuro.dev', "
                    "'Minh Le (Kuro Company Owner)', :body)"
                ),
                {
                    "id": uuid4(),
                    "tid": seed_ticket_id,
                    "uid": kuro_owner_uid,
                    "body": seed_desc,
                },
            )

    # Idempotently seed 4 realistic Kanban tasks on kuro-group
    kuro_ctx = seeded_companies.get("kuro-group")
    if kuro_ctx is not None:
        owner_uid = seeded_user_ids.get("owner@kuro.dev")
        accountant_uid = seeded_user_ids.get("accountant@kuro.dev")
        seller_uid = seeded_user_ids.get("seller@kuro.dev")
        with company_session(kuro_ctx) as conn:
            if int(conn.execute(text("SELECT COUNT(*) FROM kanban_tasks")).scalar_one()) == 0:
                branch_rows = (
                    conn.execute(
                        text(
                            "SELECT id, code FROM branches "
                            "ORDER BY is_headquarters DESC, created_at ASC"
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
                ) in seed_tasks:
                    conn.execute(
                        text(
                            "INSERT INTO kanban_tasks "
                            "(id, company_id, branch_id, task_number, title, description, "
                            "status, priority, assignee_user_id, assignee_name, assignee_email, "
                            "due_date, tags_json, position, version_lock, created_by_email) "
                            "VALUES (:id, :cid, :bid, :tnum, :title, :desc, :st, :pri, "
                            ":auid, :aname, :aemail, :due, CAST(:tags AS jsonb), :pos, 1, "
                            "'owner@kuro.dev')"
                        ),
                        {
                            "id": uuid4(),
                            "cid": kuro_ctx.company_id,
                            "bid": bid,
                            "tnum": tnum,
                            "title": title,
                            "desc": desc,
                            "st": status_val,
                            "pri": pri_val,
                            "auid": auid,
                            "aname": aname,
                            "aemail": aemail,
                            "due": due,
                            "tags": json.dumps(tags),
                            "pos": pos,
                        },
                    )


if __name__ == "__main__":
    bootstrap_and_seed()
    print("Seeded Modular SaaS Platform + Plans + 2 Companies + Branches + Modules + RBAC users.")
