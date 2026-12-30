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
    """Seeds default branches, Chart of Accounts, workspace UI/SEO, commerce, HRM, lookup & blog."""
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

        if int(conn.execute(text("SELECT COUNT(*) FROM categories")).scalar_one()) == 0:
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

        if int(conn.execute(text("SELECT COUNT(*) FROM employees")).scalar_one()) == 0:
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

        if int(conn.execute(text("SELECT COUNT(*) FROM lookup_records")).scalar_one()) == 0:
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

        if int(conn.execute(text("SELECT COUNT(*) FROM blog_posts")).scalar_one()) == 0:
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

    backfill_branch_inventory(ctx)
    backfill_seeded_visuals(ctx)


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
        for sku, img_path in sku_visuals.items():
            conn.execute(
                text(
                    "UPDATE products SET image_url = :img "
                    "WHERE upper(sku) = :sku AND (image_url IS NULL OR image_url = '')"
                ),
                {"img": img_path, "sku": sku},
            )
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

    SqlAlchemyPlanRepository().seed_default_plans()
    comp_repo = SqlAlchemyCompanyRepository()
    acct_repo = SqlAlchemyAccountingRepository()

    # Idempotently backfill Chart of Accounts & branch inventory for all existing companies
    all_companies = comp_repo.list_companies()
    for comp in all_companies:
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
        acct_repo.seed_chart_of_accounts(existing_ctx)
        backfill_branch_inventory(existing_ctx)

    seeded_companies: dict[str, CompanyContext] = {}
    for slug, name, industry, owner_email, plan_code in (
        ("kuro-group", "Kuro Retail Group", "fashion", "owner@kuro.dev", PlanCode.ENTERPRISE.value),
        (
            "volt-labs",
            "Volt Hardware Labs",
            "electronics",
            "owner@volt.dev",
            PlanCode.GROWTH.value,
        ),
    ):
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
        initialize_company_workspace(ctx)
        seeded_companies[slug] = ctx

    demo_users: list[tuple[str, str, str, bool, list[tuple[str, Role]]]] = [
        ("platform@nexus.dev", "DemoPass123!", "Doanh Su (Platform Operator)", True, []),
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
                uid = row["id"]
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


if __name__ == "__main__":
    bootstrap_and_seed()
    print("Seeded Modular SaaS Platform + Plans + 2 Companies + Branches + Modules + RBAC users.")
