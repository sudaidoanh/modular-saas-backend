from __future__ import annotations

import base64
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.bootstrap.seed import bootstrap_and_seed
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.rules import (
    SUPPORTED_LOCALES,
    apply_localized_fields,
    normalize_translations,
    resolve_locale,
)
from app.shared_kernel.infrastructure.security.sanitizers import (
    MAX_LOGO_BYTES,
    validate_logo_upload,
)
from tests.conftest import login_as

# Minimal valid 1x1 transparent PNG
_VALID_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_VALID_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_VALID_WEBP_BYTES = b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11"
_VALID_SVG_BYTES = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32">'
    b'<rect width="32" height="32" rx="6" fill="#0F766E"/>'
    b"</svg>"
)


def _owner_headers(client: TestClient, slug: str = "kuro-group") -> dict[str, str]:
    email = "owner@kuro.dev" if slug == "kuro-group" else "owner@volt.dev"
    token = login_as(client, email)
    return {"Authorization": f"Bearer {token}", "X-Company-Slug": slug}


def test_localization_domain_rules_pure_helpers() -> None:
    assert SUPPORTED_LOCALES == ("en", "vi")

    assert resolve_locale("vi") == "vi"
    assert resolve_locale("vi-VN") == "vi"
    assert resolve_locale("VI") == "vi"
    assert resolve_locale("en") == "en"
    assert resolve_locale("en-US", "vi-VN,vi;q=0.9") == "en"
    assert resolve_locale(None, "vi-VN,vi;q=0.9") == "vi"
    assert resolve_locale("", "vi") == "vi"
    assert resolve_locale(None, "en-US,en;q=0.9") == "en"
    assert resolve_locale(None, None) == "en"

    normalized = normalize_translations(
        {
            "en": {"name": "  Storm Coat  ", "ignored": "x", "description": "   "},
            "vi": {"name": "Áo khoác bão", "description": "Chống nước 3 lớp"},
            "fr": {"name": "Manteau"},
        },
        frozenset({"name", "description"}),
    )
    assert normalized == {
        "en": {"name": "Storm Coat"},
        "vi": {"name": "Áo khoác bão", "description": "Chống nước 3 lớp"},
    }

    base: dict[str, Any] = {
        "name": "Storm Coat",
        "description": "Waterproof shell",
        "seo_title": "Storm Coat SEO",
        "translations": {
            "vi": {
                "name": "Áo khoác bão",
                "seo_title": "Áo khoác bão SEO",
                "seo_description": "Mô tả SEO tiếng Việt",
            }
        },
    }
    vi_view = apply_localized_fields(base, "vi", ("name", "description"))
    assert vi_view["name"] == "Áo khoác bão"
    assert vi_view["description"] == "Waterproof shell"  # fallback when missing
    assert vi_view["seo_title"] == "Áo khoác bão SEO"
    assert vi_view["seo_description"] == "Mô tả SEO tiếng Việt"
    assert vi_view["translations"] == base["translations"]
    # Original dict not mutated
    assert base["name"] == "Storm Coat"

    en_view = apply_localized_fields(base, "en", ("name", "description"))
    assert en_view["name"] == "Storm Coat"
    assert en_view["translations"] == base["translations"]


def test_validate_logo_upload_accepts_valid_and_rejects_xss_or_oversized() -> None:
    assert validate_logo_upload(_VALID_PNG_BYTES, "logo.png", "image/png") == ("png", "image/png")
    assert validate_logo_upload(_VALID_JPEG_BYTES, "logo.jpg", "image/jpeg") == (
        "jpg",
        "image/jpeg",
    )
    assert validate_logo_upload(_VALID_WEBP_BYTES, "logo.webp", "image/webp") == (
        "webp",
        "image/webp",
    )
    assert validate_logo_upload(_VALID_SVG_BYTES, "logo.svg", "image/svg+xml") == (
        "svg",
        "image/svg+xml",
    )
    xml_svg = b'<?xml version="1.0" encoding="UTF-8"?>\n' + _VALID_SVG_BYTES
    assert validate_logo_upload(xml_svg, "logo.svg", "image/svg+xml") == ("svg", "image/svg+xml")

    bad_samples: list[bytes] = [
        b"",
        b"\x89PNG\r\n\x1a\n" + (b"0" * MAX_LOGO_BYTES),
        b"not-an-image-at-all",
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div>x</div></foreignObject></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)">x</a></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><a href="&#106;avascript:alert(1)">x</a></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><a href="&#x6a;avascript:alert(1)">x</a></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><a href="java&#x09;script:alert(1)">x</a></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><a href="vbscript:msgbox(1)">x</a></svg>',
        (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<a href="data:text/html,<script>1</script>">x</a></svg>'
        ),
        (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<image href="data:image/svg+xml;base64,PHN2Zz4="/></svg>'
        ),
        b'<svg xmlns="http://www.w3.org/2000/svg"><iframe src="https://evil.example"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><embed src="https://evil.example"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><object data="https://evil.example"/></svg>',
        b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY xxe "boom">]><svg>&xxe;</svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><animate attributeName="href"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><set attributeName="onbegin" to="1"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><use href="https://evil.example/x.svg#a"/></svg>',
    ]
    for payload in bad_samples:
        with pytest.raises(ValidationError):
            validate_logo_upload(payload, "logo.svg", "image/svg+xml")


def test_workspace_logo_upload_and_public_serving_security(client: TestClient) -> None:
    headers = _owner_headers(client, "kuro-group")
    original_ui = client.get("/api/admin/workspace/ui", headers=headers)
    assert original_ui.status_code == 200, original_ui.text
    orig = original_ui.json()

    try:
        # 1. Reject malicious SVGs, oversized payload, and invalid binary with 422
        bad_uploads = [
            (
                "evil-script.svg",
                b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
                "image/svg+xml",
            ),
            (
                "evil-onload.svg",
                b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>',
                "image/svg+xml",
            ),
            (
                "evil-entity-js.svg",
                b'<svg xmlns="http://www.w3.org/2000/svg">'
                b'<a href="&#106;avascript:alert(1)">x</a></svg>',
                "image/svg+xml",
            ),
            (
                "evil-xxe-entity.svg",
                b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x "1">]><svg>&x;</svg>',
                "image/svg+xml",
            ),
            (
                "evil-iframe.svg",
                b'<svg xmlns="http://www.w3.org/2000/svg"><iframe src="x"/></svg>',
                "image/svg+xml",
            ),
            (
                "evil-animate.svg",
                b'<svg xmlns="http://www.w3.org/2000/svg"><animate attributeName="href"/></svg>',
                "image/svg+xml",
            ),
            (
                "evil-data-svg.svg",
                b'<svg xmlns="http://www.w3.org/2000/svg">'
                b'<image href="data:image/svg+xml;base64,PHN2Zz4="/></svg>',
                "image/svg+xml",
            ),
            (
                "too-large.png",
                b"\x89PNG\r\n\x1a\n" + (b"x" * (MAX_LOGO_BYTES + 1)),
                "image/png",
            ),
            ("garbage.bin", b"MZ\x90\x00\x03\x00\x00\x00invalid", "application/octet-stream"),
        ]
        for fname, content, ctype in bad_uploads:
            bad_resp = client.post(
                "/api/admin/workspace/logo",
                headers=headers,
                files={"file": (fname, content, ctype)},
            )
            assert bad_resp.status_code == 422, f"{fname}: {bad_resp.status_code} {bad_resp.text}"

        # 2. Upload valid PNG -> served with exact Content-Type, nosniff, strict CSP
        v_before = int(
            client.get("/api/admin/workspace/ui", headers=headers).json()["version_lock"]
        )
        png_resp = client.post(
            "/api/admin/workspace/logo",
            headers=headers,
            files={"file": ("brand.png", _VALID_PNG_BYTES, "image/png")},
        )
        assert png_resp.status_code == 200, png_resp.text
        png_body = png_resp.json()
        assert png_body["content_type"] == "image/png"
        assert png_body["logo_url"].startswith("/api/public/workspace/logo?company=kuro-group&v=")
        assert png_body["version_lock"] == v_before + 1

        served_png = client.get(png_body["logo_url"])
        assert served_png.status_code == 200, served_png.text
        assert served_png.content == _VALID_PNG_BYTES
        assert served_png.headers["content-type"].startswith("image/png")
        assert served_png.headers["x-content-type-options"] == "nosniff"
        assert (
            served_png.headers["content-security-policy"]
            == "default-src 'none'; style-src 'unsafe-inline'"
        )
        assert "max-age=300" in served_png.headers["cache-control"]

        # 3. Upload valid clean SVG -> served via X-Company-Slug header too
        svg_resp = client.post(
            "/api/admin/workspace/logo",
            headers=headers,
            files={"file": ("brand.svg", _VALID_SVG_BYTES, "image/svg+xml")},
        )
        assert svg_resp.status_code == 200, svg_resp.text
        svg_body = svg_resp.json()
        assert svg_body["content_type"] == "image/svg+xml"
        assert svg_body["version_lock"] == v_before + 2

        served_svg = client.get(
            "/api/public/workspace/logo", headers={"X-Company-Slug": "kuro-group"}
        )
        assert served_svg.status_code == 200, served_svg.text
        assert served_svg.content == _VALID_SVG_BYTES
        assert served_svg.headers["content-type"].startswith("image/svg+xml")
        assert served_svg.headers["x-content-type-options"] == "nosniff"
        assert (
            served_svg.headers["content-security-policy"]
            == "default-src 'none'; style-src 'unsafe-inline'"
        )

        # 4. Unsafe logo_url rejected with 422 on PUT /api/admin/workspace/ui
        unsafe_logo_resp = client.put(
            "/api/admin/workspace/ui",
            headers=headers,
            json={
                "brand_name": orig["brand_name"],
                "logo_url": "javascript:alert(1)",
            },
        )
        assert unsafe_logo_resp.status_code == 422, unsafe_logo_resp.text

        # 5. Missing company or unknown company returns 400 / 404
        assert client.get("/api/public/workspace/logo").status_code == 400
        assert (
            client.get(
                "/api/public/workspace/logo", params={"company": "nonexistent-co-xyz"}
            ).status_code
            == 404
        )
    finally:
        restore_resp = client.put(
            "/api/admin/workspace/ui",
            headers=headers,
            json={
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
            },
        )
        assert restore_resp.status_code == 200, restore_resp.text


def test_workspace_logo_missing_in_storage_returns_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.shared_kernel.infrastructure.cloud.local_adapters import LocalObjectStorageAdapter

    def _missing(_self: LocalObjectStorageAdapter, _bucket: str, _key: str) -> bytes:
        raise FileNotFoundError("no logo uploaded")

    monkeypatch.setattr(LocalObjectStorageAdapter, "get_object", _missing)
    resp = client.get("/api/public/workspace/logo", params={"company": "kuro-group"})
    assert resp.status_code == 404


def test_workspace_logo_corrupt_or_tampered_metadata_returns_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.shared_kernel.infrastructure.cloud.local_adapters import LocalObjectStorageAdapter

    tampered_payloads = [
        b'["not-a-dict"]',
        b'{"key": "kuro-group/branding/logo.html", "content_type": "text/html"}',
        b'{"key": "kuro-group/branding/logo.svg", "content_type": "text/html"}',
        b'{"key": "volt-labs/branding/logo.png", "content_type": "image/png"}',
        b'{"key": "kuro-group/branding/../secrets.png", "content_type": "image/png"}',
    ]
    for raw_meta in tampered_payloads:
        monkeypatch.setattr(
            LocalObjectStorageAdapter,
            "get_object",
            lambda _self, _bucket, _key, payload=raw_meta: payload,
        )
        resp = client.get("/api/public/workspace/logo", params={"company": "kuro-group"})
        assert resp.status_code == 404, (
            f"Expected 404 for meta {raw_meta!r}, got {resp.status_code}"
        )


def test_seed_backfill_preserves_custom_admin_translations_and_logo(client: TestClient) -> None:
    headers = _owner_headers(client, "kuro-group")
    orig = client.get("/api/admin/workspace/ui", headers=headers).json()
    custom_logo = "/images/custom-admin-logo.svg"
    custom_translations = {
        "en": {"brand_name": "Kuro Custom Brand", "tagline": "Custom EN Tagline"},
        "vi": {"brand_name": "Kuro Tùy Chỉnh", "tagline": "Khẩu hiệu tùy chỉnh"},
    }
    try:
        upd = client.put(
            "/api/admin/workspace/ui",
            headers=headers,
            json={
                "brand_name": orig["brand_name"],
                "tagline": orig["tagline"],
                "accent_color": orig["accent_color"],
                "surface_theme": orig["surface_theme"],
                "logo_url": custom_logo,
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
                "translations": custom_translations,
            },
        )
        assert upd.status_code == 200, upd.text

        # Re-run startup seed/backfill -> custom admin values MUST NOT be overwritten
        bootstrap_and_seed()

        after = client.get("/api/admin/workspace/ui", headers=headers).json()
        assert after["logo_url"] == custom_logo
        assert after["translations"] == custom_translations
    finally:
        restore = client.put(
            "/api/admin/workspace/ui",
            headers=headers,
            json={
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
            },
        )
        assert restore.status_code == 200, restore.text


def test_bilingual_translations_and_showcase_limits_end_to_end(client: TestClient) -> None:
    # Ensure idempotent bilingual & branding backfill has run
    bootstrap_and_seed()

    headers = _owner_headers(client, "kuro-group")
    public_headers = {"X-Company-Slug": "kuro-group"}
    orig_ui = client.get("/api/admin/workspace/ui", headers=headers).json()

    tag = uuid4().hex[:6]
    cat_id: str | None = None
    prod_id: str | None = None
    blog_id: str | None = None
    lookup_id: str | None = None
    branch_id: str | None = None

    try:
        # 1. Seeded backfill check on kuro-group and volt-labs
        kuro_seed_portal = client.get(
            "/api/public/portal", headers=public_headers, params={"lang": "vi"}
        )
        assert kuro_seed_portal.status_code == 200, kuro_seed_portal.text
        kuro_seed_ui = kuro_seed_portal.json()["ui_config"]
        assert kuro_seed_ui["logo_url"]
        assert len(kuro_seed_ui["storefront_sidebar"]) >= 5
        assert "vi" in kuro_seed_ui["translations"]

        volt_seed_portal = client.get(
            "/api/public/portal",
            headers={"X-Company-Slug": "volt-labs"},
            params={"lang": "vi"},
        )
        assert volt_seed_portal.status_code == 200, volt_seed_portal.text
        assert volt_seed_portal.json()["ui_config"]["logo_url"] == "/images/logo-volt.svg"

        # 2. Category with bilingual translations
        cat_resp = client.post(
            "/api/admin/categories",
            headers=headers,
            json={
                "name": f"Techwear {tag}",
                "slug": f"techwear-{tag}",
                "description": "English category description",
                "translations": {
                    "en": {
                        "name": f"Techwear {tag}",
                        "description": "English category description",
                    },
                    "vi": {
                        "name": f"Thời trang công nghệ {tag}",
                        "description": "Mô tả danh mục tiếng Việt",
                    },
                },
            },
        )
        assert cat_resp.status_code == 201, cat_resp.text
        cat_id = cat_resp.json()["id"]
        assert cat_resp.json()["translations"]["vi"]["name"] == f"Thời trang công nghệ {tag}"

        cat_patch = client.patch(
            f"/api/admin/categories/{cat_id}",
            headers=headers,
            json={
                "translations": {
                    "en": {
                        "name": f"Techwear {tag}",
                        "description": "English category description",
                    },
                    "vi": {
                        "name": f"Thời trang công nghệ {tag}",
                        "description": "Mô tả danh mục tiếng Việt (cập nhật)",
                    },
                }
            },
        )
        assert cat_patch.status_code == 200, cat_patch.text
        assert (
            cat_patch.json()["translations"]["vi"]["description"]
            == "Mô tả danh mục tiếng Việt (cập nhật)"
        )

        # 3. Product with bilingual translations + SEO overrides
        sku = f"I18N-{tag.upper()}"
        prod_resp = client.post(
            "/api/admin/products",
            headers=headers,
            json={
                "sku": sku,
                "name": f"Alpine Shell {tag}",
                "description": "Waterproof mountain shell",
                "category_id": cat_id,
                "price_cents": 19900,
                "stock_qty": 15,
                "translations": {
                    "en": {
                        "name": f"Alpine Shell {tag}",
                        "description": "Waterproof mountain shell",
                        "seo_title": f"Alpine Shell {tag} | Official",
                        "seo_description": "Buy Alpine Shell online",
                    },
                    "vi": {
                        "name": f"Áo khoác leo núi {tag}",
                        "description": "Áo khoác chống nước chuyên dụng",
                        "seo_title": f"Áo khoác leo núi {tag} | Chính hãng",
                        "seo_description": "Mua áo khoác leo núi chính hãng",
                    },
                },
            },
        )
        assert prod_resp.status_code == 201, prod_resp.text
        prod_id = prod_resp.json()["id"]
        assert prod_resp.json()["translations"]["vi"]["name"] == f"Áo khoác leo núi {tag}"

        prod_patch = client.patch(
            f"/api/admin/products/{prod_id}",
            headers=headers,
            json={
                "translations": {
                    "en": {
                        "name": f"Alpine Shell {tag}",
                        "description": "Waterproof mountain shell",
                        "seo_title": f"Alpine Shell {tag} | Official",
                        "seo_description": "Buy Alpine Shell online",
                    },
                    "vi": {
                        "name": f"Áo khoác leo núi {tag}",
                        "description": "Áo khoác chống nước chuyên dụng",
                        "seo_title": f"Áo khoác leo núi {tag} | Chính hãng",
                        "seo_description": "Mua áo khoác leo núi chính hãng",
                    },
                }
            },
        )
        assert prod_patch.status_code == 200, prod_patch.text
        assert prod_patch.json()["translations"]["vi"]["seo_title"] == (
            f"Áo khoác leo núi {tag} | Chính hãng"
        )

        # Verify public catalog ?lang=vi vs ?lang=en + Accept-Language header
        cat_vi = client.get(
            "/api/public/catalog",
            headers=public_headers,
            params={"q": sku, "lang": "vi"},
        )
        assert cat_vi.status_code == 200
        assert cat_vi.json()[0]["name"] == f"Áo khoác leo núi {tag}"
        assert cat_vi.json()[0]["description"] == "Áo khoác chống nước chuyên dụng"
        assert cat_vi.json()[0]["seo_title"] == f"Áo khoác leo núi {tag} | Chính hãng"

        cat_hdr_vi = client.get(
            "/api/public/catalog",
            headers={**public_headers, "Accept-Language": "vi-VN,vi;q=0.9"},
            params={"q": sku},
        )
        assert cat_hdr_vi.status_code == 200
        assert cat_hdr_vi.json()[0]["name"] == f"Áo khoác leo núi {tag}"

        cat_en = client.get(
            "/api/public/catalog",
            headers=public_headers,
            params={"q": sku, "lang": "en"},
        )
        assert cat_en.status_code == 200
        assert cat_en.json()[0]["name"] == f"Alpine Shell {tag}"

        # Verify product detail ?lang=vi vs ?lang=en
        detail_vi = client.get(
            f"/api/public/products/{sku}", headers=public_headers, params={"lang": "vi"}
        )
        assert detail_vi.status_code == 200
        assert detail_vi.json()["product"]["name"] == f"Áo khoác leo núi {tag}"
        assert detail_vi.json()["product"]["seo_description"] == "Mua áo khoác leo núi chính hãng"

        detail_en = client.get(
            f"/api/public/products/{sku}", headers=public_headers, params={"lang": "en"}
        )
        assert detail_en.status_code == 200
        assert detail_en.json()["product"]["name"] == f"Alpine Shell {tag}"

        # 4. Blog post with bilingual translations (title, excerpt, body, seo_*)
        blog_slug = f"i18n-post-{tag}"
        blog_resp = client.post(
            "/api/admin/blog",
            headers=headers,
            json={
                "slug": blog_slug,
                "title": f"Global Launch {tag}",
                "excerpt": "English excerpt",
                "content_md": "English markdown body",
                "seo_title": "Global Launch SEO EN",
                "seo_description": "English SEO desc",
                "translations": {
                    "vi": {
                        "title": f"Ra mắt toàn cầu {tag}",
                        "excerpt": "Tóm tắt tiếng Việt",
                        "body": "Nội dung bài viết tiếng Việt",
                        "seo_title": "Ra mắt toàn cầu SEO VI",
                        "seo_description": "Mô tả SEO bài viết VI",
                    }
                },
            },
        )
        assert blog_resp.status_code == 201, blog_resp.text
        blog_id = blog_resp.json()["id"]

        blog_patch = client.patch(
            f"/api/admin/blog/{blog_id}",
            headers=headers,
            json={
                "translations": {
                    "vi": {
                        "title": f"Ra mắt toàn cầu {tag}",
                        "excerpt": "Tóm tắt tiếng Việt",
                        "body": "Nội dung bài viết tiếng Việt",
                        "seo_title": "Ra mắt toàn cầu SEO VI",
                        "seo_description": "Mô tả SEO bài viết VI",
                    }
                }
            },
        )
        assert blog_patch.status_code == 200, blog_patch.text
        assert blog_patch.json()["translations"]["vi"]["body"] == "Nội dung bài viết tiếng Việt"

        pub_blog_vi = client.get(
            f"/api/public/blog/{blog_slug}", headers=public_headers, params={"lang": "vi"}
        )
        assert pub_blog_vi.status_code == 200
        post_vi = pub_blog_vi.json()["post"]
        assert post_vi["title"] == f"Ra mắt toàn cầu {tag}"
        assert post_vi["excerpt"] == "Tóm tắt tiếng Việt"
        assert post_vi["content_md"] == "Nội dung bài viết tiếng Việt"
        assert post_vi["seo_title"] == "Ra mắt toàn cầu SEO VI"
        assert post_vi["seo_description"] == "Mô tả SEO bài viết VI"

        pub_blog_list_vi = client.get(
            "/api/public/blog", headers=public_headers, params={"q": blog_slug, "lang": "vi"}
        )
        assert pub_blog_list_vi.status_code == 200
        assert pub_blog_list_vi.json()[0]["title"] == f"Ra mắt toàn cầu {tag}"

        # 5. Lookup record with description + translations
        rec_code = f"LKP-{tag.upper()}"
        lookup_resp = client.post(
            "/api/admin/lookup/records",
            headers=headers,
            json={
                "record_code": rec_code,
                "category": "authenticity",
                "subject_name": f"Batch Certificate {tag}",
                "summary": "English summary",
                "description": "English full description",
                "translations": {
                    "vi": {
                        "subject_name": f"Chứng nhận lô hàng {tag}",
                        "summary": "Tóm tắt tiếng Việt",
                        "description": "Mô tả chi tiết chứng nhận tiếng Việt",
                    }
                },
            },
        )
        assert lookup_resp.status_code == 201, lookup_resp.text
        lookup_id = lookup_resp.json()["id"]
        assert lookup_resp.json()["description"] == "English full description"

        lookup_patch = client.patch(
            f"/api/admin/lookup/records/{lookup_id}",
            headers=headers,
            json={
                "description": "English updated description",
                "translations": {
                    "vi": {
                        "subject_name": f"Chứng nhận lô hàng {tag}",
                        "summary": "Tóm tắt tiếng Việt",
                        "description": "Mô tả chi tiết chứng nhận tiếng Việt",
                    }
                },
            },
        )
        assert lookup_patch.status_code == 200, lookup_patch.text
        assert lookup_patch.json()["description"] == "English updated description"

        pub_lookup_vi = client.get(
            "/api/public/lookup", headers=public_headers, params={"q": rec_code, "lang": "vi"}
        )
        assert pub_lookup_vi.status_code == 200
        rec_vi = pub_lookup_vi.json()[0]
        assert rec_vi["subject_name"] == f"Chứng nhận lô hàng {tag}"
        assert rec_vi["summary"] == "Tóm tắt tiếng Việt"
        assert rec_vi["description"] == "Mô tả chi tiết chứng nhận tiếng Việt"

        # 6. Branch with description + translations
        branch_resp = client.post(
            "/api/admin/branches",
            headers=headers,
            json={
                "code": f"BR-{tag[:4].upper()}",
                "name": f"Da Nang Hub {tag}",
                "city": "Da Nang",
                "address": "123 Bach Dang St",
                "description": "Central Vietnam fulfillment center",
                "translations": {
                    "vi": {
                        "name": f"Chi nhánh Đà Nẵng {tag}",
                        "address": "123 Đường Bạch Đằng",
                        "description": "Trung tâm phân phối khu vực miền Trung",
                    }
                },
            },
        )
        assert branch_resp.status_code == 201, branch_resp.text
        branch_id = branch_resp.json()["id"]
        assert branch_resp.json()["description"] == "Central Vietnam fulfillment center"

        branch_patch = client.patch(
            f"/api/admin/branches/{branch_id}",
            headers=headers,
            json={
                "description": "Updated Central Vietnam hub",
                "translations": {
                    "vi": {
                        "name": f"Chi nhánh Đà Nẵng {tag}",
                        "address": "123 Đường Bạch Đằng",
                        "description": "Trung tâm phân phối khu vực miền Trung",
                    }
                },
            },
        )
        assert branch_patch.status_code == 200, branch_patch.text
        assert branch_patch.json()["description"] == "Updated Central Vietnam hub"

        # 7. Workspace UI update: showcase limits + storefront sidebar + bilingual SEO/brand
        custom_sidebar = [
            {"id": "home", "label": "Home", "path": "/", "enabled": True},
            {"id": "shop", "label": "Shop", "path": "/catalog", "enabled": True},
        ]
        ui_update = client.put(
            "/api/admin/workspace/ui",
            headers=headers,
            json={
                "brand_name": "Kuro Retail Group",
                "tagline": "English Tagline",
                "accent_color": orig_ui["accent_color"],
                "surface_theme": orig_ui["surface_theme"],
                "logo_url": "/images/logo-kuro.svg",
                "seo_title": "Kuro EN Title",
                "seo_description": "Kuro EN Desc",
                "seo_keywords": "kuro, fashion",
                "header_menu": orig_ui["header_menu"],
                "homepage_blocks": orig_ui["homepage_blocks"],
                "sidebar_items": orig_ui["sidebar_items"],
                "dashboard_panels": orig_ui["dashboard_panels"],
                "show_storefront_sidebar": False,
                "storefront_sidebar": custom_sidebar,
                "home_featured_limit": 2,
                "home_blog_limit": 1,
                "home_lookup_limit": 1,
                "translations": {
                    "en": {
                        "brand_name": "Kuro Retail Group",
                        "tagline": "English Tagline",
                        "seo_title": "Kuro EN Title",
                        "seo_description": "Kuro EN Desc",
                        "seo_keywords": "kuro, fashion",
                    },
                    "vi": {
                        "brand_name": "Tập đoàn Bán lẻ Kuro",
                        "tagline": "Cổng bán lẻ đa chi nhánh",
                        "seo_title": "Kuro Việt Nam — Cửa hàng chính hãng",
                        "seo_description": "Mua sắm chính hãng và tra cứu bảo hành tại Kuro",
                        "seo_keywords": "kuro, thời trang, đa chi nhánh",
                    },
                },
            },
        )
        assert ui_update.status_code == 200, ui_update.text
        updated_ui = ui_update.json()
        assert updated_ui["show_storefront_sidebar"] is False
        assert updated_ui["storefront_sidebar"] == custom_sidebar
        assert updated_ui["home_featured_limit"] == 2
        assert updated_ui["home_blog_limit"] == 1
        assert updated_ui["home_lookup_limit"] == 1

        # Verify GET /api/public/portal?lang=vi respects showcase limits, totals & bilingual fields
        portal_vi = client.get("/api/public/portal", headers=public_headers, params={"lang": "vi"})
        assert portal_vi.status_code == 200, portal_vi.text
        pv = portal_vi.json()
        assert pv["ui_config"]["brand_name"] == "Tập đoàn Bán lẻ Kuro"
        assert pv["ui_config"]["tagline"] == "Cổng bán lẻ đa chi nhánh"
        assert pv["ui_config"]["seo_title"] == "Kuro Việt Nam — Cửa hàng chính hãng"
        assert pv["ui_config"]["show_storefront_sidebar"] is False
        assert pv["ui_config"]["storefront_sidebar"] == custom_sidebar
        assert pv["ui_config"]["home_featured_limit"] == 2
        assert pv["ui_config"]["home_blog_limit"] == 1
        assert pv["ui_config"]["home_lookup_limit"] == 1

        assert len(pv["products"]) <= 2
        assert len(pv["blog_posts"]) <= 1
        assert len(pv["lookup_records"]) <= 1
        assert pv["total_products"] >= len(pv["products"])
        assert pv["total_blog_posts"] >= len(pv["blog_posts"])
        assert pv["total_lookup_records"] >= len(pv["lookup_records"])

        matched_branch = next((b for b in pv["branches"] if b["id"] == branch_id), None)
        assert matched_branch is not None
        assert matched_branch["name"] == f"Chi nhánh Đà Nẵng {tag}"
        assert matched_branch["address"] == "123 Đường Bạch Đằng"
        assert matched_branch["description"] == "Trung tâm phân phối khu vực miền Trung"

        matched_cat = next((c for c in pv["categories"] if c["id"] == cat_id), None)
        assert matched_cat is not None
        assert matched_cat["name"] == f"Thời trang công nghệ {tag}"
        assert matched_cat["description"] == "Mô tả danh mục tiếng Việt (cập nhật)"

        # Verify GET /api/public/portal?lang=en returns English strings
        portal_en = client.get("/api/public/portal", headers=public_headers, params={"lang": "en"})
        assert portal_en.status_code == 200
        pe = portal_en.json()
        assert pe["ui_config"]["brand_name"] == "Kuro Retail Group"
        assert pe["ui_config"]["tagline"] == "English Tagline"
    finally:
        if prod_id:
            client.delete(f"/api/admin/products/{prod_id}", headers=headers)
        if cat_id:
            client.delete(f"/api/admin/categories/{cat_id}", headers=headers)
        if blog_id:
            client.delete(f"/api/admin/blog/{blog_id}", headers=headers)
        if lookup_id:
            client.delete(f"/api/admin/lookup/records/{lookup_id}", headers=headers)
        if branch_id:
            client.delete(f"/api/admin/branches/{branch_id}", headers=headers)
        restore_ui = client.put(
            "/api/admin/workspace/ui",
            headers=headers,
            json={
                "brand_name": orig_ui["brand_name"],
                "tagline": orig_ui["tagline"],
                "accent_color": orig_ui["accent_color"],
                "surface_theme": orig_ui["surface_theme"],
                "logo_url": orig_ui["logo_url"],
                "seo_title": orig_ui["seo_title"],
                "seo_description": orig_ui["seo_description"],
                "seo_keywords": orig_ui["seo_keywords"],
                "header_menu": orig_ui["header_menu"],
                "homepage_blocks": orig_ui["homepage_blocks"],
                "sidebar_items": orig_ui["sidebar_items"],
                "dashboard_panels": orig_ui["dashboard_panels"],
                "show_storefront_sidebar": orig_ui["show_storefront_sidebar"],
                "storefront_sidebar": orig_ui["storefront_sidebar"],
                "home_featured_limit": orig_ui["home_featured_limit"],
                "home_blog_limit": orig_ui["home_blog_limit"],
                "home_lookup_limit": orig_ui["home_lookup_limit"],
                "translations": orig_ui["translations"],
            },
        )
        assert restore_ui.status_code == 200, restore_ui.text
