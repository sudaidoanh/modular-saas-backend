from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.modules.commerce.infrastructure.repository import SqlAlchemyCommerceRepository
from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
from app.organization.workspace.application.service import WorkspaceApplicationService
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.exceptions import ValidationError
from tests.conftest import login_as


def _owner_headers(client: TestClient, slug: str = "kuro-group") -> dict[str, str]:
    email = "owner@kuro.dev" if slug == "kuro-group" else "owner@volt.dev"
    token = login_as(client, email)
    return {"Authorization": f"Bearer {token}", "X-Company-Slug": slug}


def _restore_layout(client: TestClient, headers: dict[str, str], orig: dict[str, Any]) -> None:
    payload: dict[str, Any] = {
        "brand_name": orig["brand_name"],
        "tagline": orig["tagline"],
        "accent_color": orig["accent_color"],
        "surface_theme": orig["surface_theme"],
        "logo_url": orig["logo_url"],
        "seo_title": orig["seo_title"],
        "seo_description": orig["seo_description"],
        "seo_keywords": orig["seo_keywords"],
        "header_menu": orig["header_menu"],
        "homepage_blocks": orig["homepage_blocks"],
        "sidebar_items": orig["sidebar_items"],
        "dashboard_panels": orig["dashboard_panels"],
        "show_storefront_sidebar": orig["show_storefront_sidebar"],
        "storefront_sidebar": orig["storefront_sidebar"],
        "home_featured_limit": orig["home_featured_limit"],
        "home_blog_limit": orig["home_blog_limit"],
        "home_lookup_limit": orig["home_lookup_limit"],
        "translations": orig["translations"],
        "custom_pages": orig.get("custom_pages", []),
    }
    resp = client.put("/api/admin/layout", headers=headers, json=payload)
    assert resp.status_code == 200, resp.text


def _base_layout_payload(
    orig: dict[str, Any], *, version_lock: int | None = None
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "brand_name": orig["brand_name"],
        "tagline": orig["tagline"],
        "accent_color": orig["accent_color"],
        "surface_theme": orig["surface_theme"],
        "seo_title": orig["seo_title"],
        "seo_description": orig["seo_description"],
        "seo_keywords": orig["seo_keywords"],
        "header_menu": orig["header_menu"],
        "homepage_blocks": orig["homepage_blocks"],
        "sidebar_items": orig["sidebar_items"],
        "dashboard_panels": orig["dashboard_panels"],
    }
    if version_lock is not None:
        payload["version_lock"] = version_lock
    return payload


def test_custom_pages_crud_version_lock_partial_preserve_and_nav_label_vi(
    client: TestClient,
) -> None:
    headers = _owner_headers(client, "kuro-group")
    orig = client.get("/api/admin/layout", headers=headers).json()
    tag = uuid4().hex[:6]
    pub_slug = f"about-kuro-{tag}"
    draft_slug = f"internal-draft-{tag}"

    custom_pages = [
        {
            "slug": pub_slug,
            "title": "About Kuro Group",
            "title_vi": "Giới thiệu Tập đoàn Kuro",
            "subtitle": "Modular commerce built for scale",
            "subtitle_vi": "Thương mại mô-đun mở rộng linh hoạt",
            "seo_title": "About Kuro | Official",
            "seo_title_vi": "Giới thiệu Kuro | Chính hãng",
            "seo_description": "Discover our branches and mission",
            "seo_description_vi": "Khám phá chi nhánh và sứ mệnh của chúng tôi",
            "published": True,
            "sections": [
                {
                    "id": "hero-1",
                    "type": "hero",
                    "heading": "Crafted for Performance",
                    "heading_vi": "Thiết kế cho hiệu năng",
                    "body": "Multi-branch retail excellence.",
                    "body_vi": "Bán lẻ đa chi nhánh chuẩn mực.",
                    "cta_label": "Browse Catalog",
                    "cta_label_vi": "Xem danh mục",
                    "cta_href": "/catalog",
                },
                {
                    "type": "cards",
                    "heading": "Core Pillars",
                    "heading_vi": "Trụ cột cốt lõi",
                    "body": "Why customers trust us.",
                    "body_vi": "",
                    "items": [
                        {
                            "title": "Warranty",
                            "title_vi": "Bảo hành",
                            "description": "24-month official coverage.",
                            "description_vi": "Bảo hành chính hãng 24 tháng.",
                        },
                        {
                            "title": "Nationwide Hubs",
                            "title_vi": "",
                            "description": "Fast dispatch from HCM and Hanoi.",
                            "description_vi": "",
                        },
                    ],
                },
                {
                    "id": "prod-1",
                    "type": "products",
                    "heading": "Featured Drops",
                    "heading_vi": "Sản phẩm nổi bật",
                    "category_slug": "outerwear",
                },
            ],
        },
        {
            "slug": draft_slug,
            "title": "Draft Roadmap",
            "title_vi": "Lộ trình nháp",
            "published": False,
            "sections": [
                {
                    "type": "rich_text",
                    "heading": "Internal Preview",
                    "body": "Not yet published.",
                }
            ],
        },
    ]

    header_menu_with_vi = [
        {"label": "Catalog", "label_vi": "Danh mục", "href": "/catalog"},
        {"label": "About", "label_vi": "Giới thiệu", "href": f"/p/{pub_slug}"},
    ]
    sidebar_with_vi = [
        {"id": "home", "label": "Home", "label_vi": "Trang chủ", "path": "/", "enabled": True},
        {
            "id": "about",
            "label": "About",
            "label_vi": "Giới thiệu",
            "path": f"/p/{pub_slug}",
            "enabled": True,
        },
    ]

    try:
        # 1. Save custom_pages + label_vi on nav menus with optimistic version_lock
        save_payload = _base_layout_payload(orig, version_lock=orig["version_lock"])
        save_payload["header_menu"] = header_menu_with_vi
        save_payload["storefront_sidebar"] = sidebar_with_vi
        save_payload["custom_pages"] = custom_pages

        saved = client.put("/api/admin/layout", headers=headers, json=save_payload)
        assert saved.status_code == 200, saved.text
        saved_body = saved.json()
        assert saved_body["version_lock"] == orig["version_lock"] + 1
        assert len(saved_body["custom_pages"]) == 2
        assert saved_body["custom_pages"][0]["slug"] == pub_slug
        assert saved_body["custom_pages"][0]["id"]  # auto-generated when blank
        assert saved_body["custom_pages"][0]["sections"][1]["id"]  # auto-generated section id
        assert saved_body["header_menu"][0]["label_vi"] == "Danh mục"
        assert saved_body["storefront_sidebar"][1]["label_vi"] == "Giới thiệu"

        # 2. Stale version_lock is rejected with 409
        stale = client.put("/api/admin/layout", headers=headers, json=save_payload)
        assert stale.status_code == 409, stale.text

        # 3. Partial PUT without custom_pages MUST preserve existing custom_pages!
        partial_payload = _base_layout_payload(orig, version_lock=saved_body["version_lock"])
        partial_payload["tagline"] = f"Updated tagline {tag}"
        partial = client.put("/api/admin/layout", headers=headers, json=partial_payload)
        assert partial.status_code == 200, partial.text
        partial_body = partial.json()
        assert partial_body["tagline"] == f"Updated tagline {tag}"
        assert len(partial_body["custom_pages"]) == 2
        assert [p["slug"] for p in partial_body["custom_pages"]] == [pub_slug, draft_slug]

        # 4. GET /api/public/pages/{slug}?lang=en returns EN localized content + portal data
        pub_headers = {"X-Company-Slug": "kuro-group"}
        en_resp = client.get(
            f"/api/public/pages/{pub_slug}", headers=pub_headers, params={"lang": "en"}
        )
        assert en_resp.status_code == 200, en_resp.text
        en_data = en_resp.json()
        assert en_data["company"]["slug"] == "kuro-group"
        assert "cloud_provider" in en_data
        assert en_data["locale"] == "en"
        assert en_data["ui_config"]["brand_name"]
        assert isinstance(en_data["branches"], list)
        assert isinstance(en_data["categories"], list)
        assert isinstance(en_data["products"], list)

        # Public endpoints MUST NEVER expose draft (published=False) pages in ui_config.custom_pages
        for public_url in (
            "/api/portal",
            "/api/public/portal",
            f"/api/public/pages/{pub_slug}",
        ):
            pub_resp = client.get(public_url, headers=pub_headers)
            assert pub_resp.status_code == 200, pub_resp.text
            exposed_pages = pub_resp.json()["ui_config"]["custom_pages"]
            exposed_slugs = {p["slug"] for p in exposed_pages}
            assert pub_slug in exposed_slugs, f"{public_url} missing published page"
            assert draft_slug not in exposed_slugs, f"{public_url} leaked draft page!"
            assert all(p.get("published", True) is True for p in exposed_pages)

        en_page = en_data["page"]
        assert en_page["slug"] == pub_slug
        assert en_page["title"] == "About Kuro Group"
        assert en_page["subtitle"] == "Modular commerce built for scale"
        assert en_page["seo_title"] == "About Kuro | Official"
        assert en_page["seo_description"] == "Discover our branches and mission"
        assert en_page["sections"][0]["heading"] == "Crafted for Performance"
        assert en_page["sections"][0]["body"] == "Multi-branch retail excellence."
        assert en_page["sections"][0]["cta_label"] == "Browse Catalog"
        assert en_page["sections"][0]["cta_href"] == "/catalog"
        assert en_page["sections"][1]["items"][0]["title"] == "Warranty"
        assert en_page["sections"][1]["items"][0]["description"] == "24-month official coverage."

        # 5. GET /api/public/pages/{slug}?lang=vi (and case-insensitive slug) resolves VI + fallback
        vi_resp = client.get(
            f"/api/public/pages/{pub_slug.upper()}",
            headers=pub_headers,
            params={"lang": "vi"},
        )
        assert vi_resp.status_code == 200, vi_resp.text
        assert vi_resp.json()["locale"] == "vi"
        vi_page = vi_resp.json()["page"]
        assert vi_page["title"] == "Giới thiệu Tập đoàn Kuro"
        assert vi_page["subtitle"] == "Thương mại mô-đun mở rộng linh hoạt"
        assert vi_page["seo_title"] == "Giới thiệu Kuro | Chính hãng"
        assert vi_page["seo_description"] == "Khám phá chi nhánh và sứ mệnh của chúng tôi"
        assert vi_page["sections"][0]["heading"] == "Thiết kế cho hiệu năng"
        assert vi_page["sections"][0]["body"] == "Bán lẻ đa chi nhánh chuẩn mực."
        assert vi_page["sections"][0]["cta_label"] == "Xem danh mục"
        # Empty body_vi falls back to EN body
        assert vi_page["sections"][1]["heading"] == "Trụ cột cốt lõi"
        assert vi_page["sections"][1]["body"] == "Why customers trust us."
        assert vi_page["sections"][1]["items"][0]["title"] == "Bảo hành"
        assert vi_page["sections"][1]["items"][0]["description"] == "Bảo hành chính hãng 24 tháng."
        # Empty VI item fields fall back to EN
        assert vi_page["sections"][1]["items"][1]["title"] == "Nationwide Hubs"
        assert vi_page["sections"][1]["items"][1]["description"] == (
            "Fast dispatch from HCM and Hanoi."
        )

        # Accept-Language: vi-VN also resolves Vietnamese
        hdr_vi_resp = client.get(
            f"/api/public/pages/{pub_slug}",
            headers={**pub_headers, "Accept-Language": "vi-VN,vi;q=0.9"},
        )
        assert hdr_vi_resp.status_code == 200, hdr_vi_resp.text
        assert hdr_vi_resp.json()["page"]["title"] == "Giới thiệu Tập đoàn Kuro"

        # 6. Draft page returns 404 publicly and is excluded from sitemap; published IS in sitemap
        draft_resp = client.get(f"/api/public/pages/{draft_slug}", headers=pub_headers)
        assert draft_resp.status_code == 404, draft_resp.text

        sitemap_resp = client.get("/api/public/sitemap-data", headers=pub_headers)
        assert sitemap_resp.status_code == 200, sitemap_resp.text
        sitemap = sitemap_resp.json()
        assert "custom_page_slugs" in sitemap
        slug_entries = {entry["slug"]: entry for entry in sitemap["custom_page_slugs"]}
        assert pub_slug in slug_entries
        assert slug_entries[pub_slug]["updated_at"] == sitemap["updated_at"]
        assert draft_slug not in slug_entries

        # 7. Cross-tenant isolation: kuro-group custom page MUST return 404 on volt-labs!
        cross_tenant = client.get(
            f"/api/public/pages/{pub_slug}",
            headers={"X-Company-Slug": "volt-labs"},
        )
        assert cross_tenant.status_code == 404, cross_tenant.text

        volt_sitemap = client.get(
            "/api/public/sitemap-data",
            headers={"X-Company-Slug": "volt-labs"},
        )
        assert volt_sitemap.status_code == 200, volt_sitemap.text
        volt_slugs = {e["slug"] for e in volt_sitemap.json()["custom_page_slugs"]}
        assert pub_slug not in volt_slugs
    finally:
        _restore_layout(client, headers, orig)


def test_custom_pages_validation_rejects_malformed_and_unsafe_payloads(
    client: TestClient,
) -> None:
    headers = _owner_headers(client, "kuro-group")
    orig = client.get("/api/admin/layout", headers=headers).json()

    def _put_pages(pages: list[dict[str, Any]]) -> Any:
        payload = _base_layout_payload(orig)
        payload["custom_pages"] = pages
        return client.put("/api/admin/layout", headers=headers, json=payload)

    try:
        # 1. Duplicate slug within same company (case-insensitive)
        dup_resp = _put_pages(
            [
                {"slug": "promo-page", "title": "Promo 1"},
                {"slug": "PROMO-PAGE", "title": "Promo 2"},
            ]
        )
        assert dup_resp.status_code in (400, 422), dup_resp.text

        # 2. Invalid slugs (path traversal, spaces, punctuation, leading dash, >64 chars)
        for bad_slug in ("../etc", "bad slug!", "-leading", "trailing-", "a--b", "", "a" * 65):
            resp = _put_pages([{"slug": bad_slug, "title": "Valid Title"}])
            assert resp.status_code in (400, 422), f"Expected reject for {bad_slug!r}: {resp.text}"

        # 3. Missing / blank title
        for bad_title in ("", "   "):
            resp = _put_pages([{"slug": "valid-slug", "title": bad_title}])
            assert resp.status_code in (400, 422), resp.text

        # 4. Unsafe cta_href schemes (javascript:, data:, vbscript:, protocol-relative //evil.com)
        for unsafe_href in (
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "//evil.com/phish",
        ):
            resp = _put_pages(
                [
                    {
                        "slug": "xss-check",
                        "title": "XSS Check",
                        "sections": [
                            {
                                "type": "cta_banner",
                                "heading": "Click",
                                "cta_label": "Go",
                                "cta_href": unsafe_href,
                            }
                        ],
                    }
                ]
            )
            assert resp.status_code in (400, 422), (
                f"Expected reject for {unsafe_href!r}: {resp.text}"
            )

        # 5. Invalid section type
        bad_sec_resp = _put_pages(
            [
                {
                    "slug": "bad-section-type",
                    "title": "Bad Section",
                    "sections": [{"type": "raw_html_script", "heading": "Nope"}],
                }
            ]
        )
        assert bad_sec_resp.status_code in (400, 422), bad_sec_resp.text

        # 6. Exceeds max 50 custom pages
        too_many_pages = [{"slug": f"page-{i}", "title": f"Page {i}"} for i in range(51)]
        assert _put_pages(too_many_pages).status_code in (400, 422)

        # 7. Exceeds max 20 sections per page
        too_many_sections = [
            {
                "slug": "many-sections",
                "title": "Many Sections",
                "sections": [{"type": "rich_text", "heading": f"S{i}"} for i in range(21)],
            }
        ]
        assert _put_pages(too_many_sections).status_code in (400, 422)

        # 8. Exceeds max 12 items per section
        too_many_items = [
            {
                "slug": "many-items",
                "title": "Many Items",
                "sections": [
                    {
                        "type": "cards",
                        "heading": "Cards",
                        "items": [{"title": f"Item {i}"} for i in range(13)],
                    }
                ],
            }
        ]
        assert _put_pages(too_many_items).status_code in (400, 422)

        # 9. Reserved slugs rejected
        for reserved in (
            "admin",
            "api",
            "catalog",
            "blog",
            "lookup",
            "login",
            "my-portal",
            "sitemap",
        ):
            resp = _put_pages([{"slug": reserved, "title": "Reserved Attempt"}])
            assert resp.status_code in (400, 422), f"Expected reject for reserved {reserved!r}"

        # 10. Non-string slugs rejected (must NOT coerce None/True/123 to 'none'/'true'/'123')
        for non_str_slug in (None, True, 123, ["a"]):
            resp = _put_pages([{"slug": non_str_slug, "title": "Non-String Slug"}])
            assert resp.status_code in (400, 422), f"Expected reject for {non_str_slug!r}"

        # 11. Oversized cta_href (>500 chars) rejected
        long_href_resp = _put_pages(
            [
                {
                    "slug": "long-href-page",
                    "title": "Long Href",
                    "sections": [
                        {
                            "type": "cta_banner",
                            "heading": "Go",
                            "cta_href": "/" + ("a" * 501),
                        }
                    ],
                }
            ]
        )
        assert long_href_resp.status_code in (400, 422), long_href_resp.text

        # 12. Invalid label_vi type or >120 chars rejected on header_menu & storefront_sidebar
        for nav_field in ("header_menu", "storefront_sidebar"):
            for bad_label_vi in (123, True, "x" * 121):
                nav_payload = _base_layout_payload(orig)
                nav_payload[nav_field] = [
                    {"label": "Home", "label_vi": bad_label_vi, "href": "/", "path": "/"}
                ]
                bad_nav = client.put("/api/admin/layout", headers=headers, json=nav_payload)
                assert bad_nav.status_code in (400, 422), (
                    f"Expected reject for {nav_field}.label_vi={bad_label_vi!r}"
                )
    finally:
        _restore_layout(client, headers, orig)


def test_custom_page_fast_fail_404_and_service_layer_validation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _owner_headers(client, "kuro-group")
    orig = client.get("/api/admin/layout", headers=headers).json()
    tag = uuid4().hex[:6]
    draft_slug = f"fast-fail-draft-{tag}"

    try:
        save_payload = _base_layout_payload(orig, version_lock=orig["version_lock"])
        save_payload["custom_pages"] = [
            {"slug": draft_slug, "title": "Draft Page", "published": False}
        ]
        saved = client.put("/api/admin/layout", headers=headers, json=save_payload)
        assert saved.status_code == 200, saved.text

        # Fast-fail 404 MUST NOT query branches/categories/products
        def _must_not_query(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("Should not query downstream repositories on 404!")

        monkeypatch.setattr(SqlAlchemyBranchRepository, "list_branches", _must_not_query)
        monkeypatch.setattr(SqlAlchemyCommerceRepository, "list_categories", _must_not_query)
        monkeypatch.setattr(SqlAlchemyCommerceRepository, "list_products", _must_not_query)

        pub_headers = {"X-Company-Slug": "kuro-group"}
        assert (
            client.get("/api/public/pages/no-such-page-xyz", headers=pub_headers).status_code == 404
        )
        assert client.get(f"/api/public/pages/{draft_slug}", headers=pub_headers).status_code == 404

        # Direct WorkspaceApplicationService.update_layout() MUST enforce custom_pages validation
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        svc = WorkspaceApplicationService()
        direct_payload = _base_layout_payload(orig)
        direct_payload["custom_pages"] = [{"slug": "admin", "title": "Bypass Attempt"}]
        with pytest.raises(ValidationError):
            svc.update_layout(ctx, direct_payload, actor_email="owner@kuro.dev", actor_role="owner")
    finally:
        _restore_layout(client, headers, orig)
