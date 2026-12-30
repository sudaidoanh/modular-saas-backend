from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.bootstrap.app_factory import create_app
from app.modules.async_jobs.application.service import AsyncJobsApplicationService
from app.shared_kernel.domain.exceptions import AuthenticationError, ValidationError
from app.shared_kernel.infrastructure.config import (
    Settings,
    get_settings,
    validate_production_security,
)
from app.shared_kernel.infrastructure.db.session import control_session
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.infrastructure.security.jwt_service import (
    DUMMY_PASSWORD_HASH,
    create_customer_portal_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.shared_kernel.infrastructure.security.rate_limiter import (
    SlidingWindowRateLimiter,
    security_rate_limiter,
)
from app.shared_kernel.infrastructure.security.sanitizers import (
    sanitize_csv_cell,
    sanitize_log_value,
    validate_safe_url,
)
from tests.conftest import login_as


def test_a01_cross_tenant_rls_token_use_isolation_and_strict_cors(client: TestClient) -> None:
    admin_tok = login_as(client, "owner@kuro.dev")
    settings = get_settings()
    decoded_raw = jwt.decode(admin_tok, settings.jwt_secret, algorithms=["HS256"])
    assert decoded_raw["token_use"] == "access"

    # Access tokens without explicit token_use="access" must be rejected
    now = datetime.now(UTC)
    legacy_without_use = str(
        jwt.encode(
            {
                "sub": str(uuid4()),
                "email": "legacy@kuro.dev",
                "full_name": "Legacy",
                "is_platform_admin": False,
                "memberships": {},
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(minutes=10)).timestamp()),
            },
            settings.jwt_secret,
            algorithm="HS256",
        )
    )
    with pytest.raises(AuthenticationError):
        decode_access_token(legacy_without_use)

    # Customer JWT rejected on admin API; Admin JWT rejected on customer portal
    cust_tok = create_customer_portal_token("kuro-group", "buyer@example.test")
    assert (
        client.get(
            "/api/admin/dashboard",
            headers={"Authorization": f"Bearer {cust_tok}", "X-Company-Slug": "kuro-group"},
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/public/customer/orders",
            headers={"Authorization": f"Bearer {admin_tok}", "X-Company-Slug": "kuro-group"},
        ).status_code
        == 401
    )

    # Cross-tenant RBAC + RLS isolation
    assert (
        client.get(
            "/api/admin/products",
            headers={"Authorization": f"Bearer {admin_tok}", "X-Company-Slug": "volt-labs"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/public/products/KURO-SHL-01",
            headers={"X-Company-Slug": "volt-labs"},
        ).status_code
        == 404
    )

    # Strict CORS: explicit methods & headers (never "*")
    preflight = client.options(
        "/api/portal",
        headers={
            "Origin": "http://kuro-group.localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, X-Company-Slug, Idempotency-Key",
        },
    )
    assert preflight.status_code == 200, preflight.text
    assert (
        preflight.headers.get("access-control-allow-origin") == "http://kuro-group.localhost:3000"
    )
    allowed_methods = preflight.headers.get("access-control-allow-methods", "")
    assert "*" not in allowed_methods
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        assert method in allowed_methods
    allowed_headers = preflight.headers.get("access-control-allow-headers", "")
    assert "*" not in allowed_headers
    assert "authorization" in allowed_headers.lower()

    # Disallowed origin gets no allow-origin header
    evil_preflight = client.options(
        "/api/portal",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in evil_preflight.headers


def test_a02_production_secret_fail_closed_and_pbkdf2_hashing() -> None:
    hashed = hash_password("StrongPass123!")
    parts = hashed.split("$")
    assert len(parts) == 4
    assert parts[0] == "pbkdf2_sha256"
    assert parts[1] == "200000"
    assert verify_password("StrongPass123!", hashed) is True
    assert verify_password("WrongPass!", hashed) is False
    assert DUMMY_PASSWORD_HASH.startswith("pbkdf2_sha256$200000$")

    # Development settings pass without raising
    validate_production_security(Settings(environment="development"))

    strong_jwt = "prod-jwt-signing-secret-with-more-than-32-chars-012345"
    strong_wh = "prod-webhook-hmac-secret-with-more-than-32-chars-98765"

    # Production with dev default JWT secret -> RuntimeError
    with pytest.raises(RuntimeError, match="jwt_secret"):
        validate_production_security(
            Settings(
                environment="production",
                payment_webhook_secret=strong_wh,
                allow_sandbox_otp_hint=False,
            )
        )

    # Production with short JWT secret -> RuntimeError
    with pytest.raises(RuntimeError, match="jwt_secret"):
        validate_production_security(
            Settings(
                environment="production",
                jwt_secret="too-short",
                payment_webhook_secret=strong_wh,
                allow_sandbox_otp_hint=False,
            )
        )

    # Production with dev default payment webhook secret -> RuntimeError
    with pytest.raises(RuntimeError, match="payment_webhook_secret"):
        validate_production_security(
            Settings(
                environment="production",
                jwt_secret=strong_jwt,
                allow_sandbox_otp_hint=False,
            )
        )

    # Production with short payment webhook secret -> RuntimeError
    with pytest.raises(RuntimeError, match="payment_webhook_secret"):
        validate_production_security(
            Settings(
                environment="production",
                jwt_secret=strong_jwt,
                payment_webhook_secret="short-webhook",
                allow_sandbox_otp_hint=False,
            )
        )

    # Production with allow_sandbox_otp_hint=True -> RuntimeError
    with pytest.raises(RuntimeError, match="allow_sandbox_otp_hint"):
        validate_production_security(
            Settings(
                environment="production",
                jwt_secret=strong_jwt,
                payment_webhook_secret=strong_wh,
                allow_sandbox_otp_hint=True,
            )
        )

    # Production with whitespace-padded dev default secrets -> RuntimeError
    with pytest.raises(RuntimeError, match="jwt_secret"):
        validate_production_security(
            Settings(
                environment="production",
                jwt_secret="  dev-modular-saas-jwt-secret-change-in-prod  ",
                payment_webhook_secret=strong_wh,
                allow_sandbox_otp_hint=False,
            )
        )

    with pytest.raises(RuntimeError, match="payment_webhook_secret"):
        validate_production_security(
            Settings(
                environment="production",
                jwt_secret=strong_jwt,
                payment_webhook_secret="  dev-sandbox-hmac-secret-2026  ",
                allow_sandbox_otp_hint=False,
            )
        )

    # Production with strong secrets & sandbox OTP disabled -> passes
    validate_production_security(
        Settings(
            environment="production",
            jwt_secret=strong_jwt,
            payment_webhook_secret=strong_wh,
            allow_sandbox_otp_hint=False,
        )
    )


def test_a03_sql_injection_payloads_rejected_or_parameterized(client: TestClient) -> None:
    owner_tok = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_tok}", "X-Company-Slug": "kuro-group"}

    sqli_slug = client.get(
        "/api/portal",
        headers={"X-Company-Slug": "kuro-group' OR '1'='1"},
    )
    assert sqli_slug.status_code == 404

    sqli_search = client.get(
        "/api/admin/products",
        headers=owner_headers,
        params={"q": "' OR '1'='1' --"},
    )
    assert sqli_search.status_code == 200
    assert sqli_search.json() == []

    sqli_blog = client.get(
        "/api/public/blog/nonexistent' OR '1'='1",
        headers={"X-Company-Slug": "kuro-group"},
    )
    assert sqli_blog.status_code == 404


def test_a03_csv_formula_injection_neutralized() -> None:
    assert sanitize_csv_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_csv_cell("+1+1") == "'+1+1"
    assert sanitize_csv_cell("-2+3") == "'-2+3"
    assert sanitize_csv_cell("@SUM(1+1)") == "'@SUM(1+1)"
    assert sanitize_csv_cell("\t=1+1") == "'\t=1+1"
    assert sanitize_csv_cell("\r=1+1") == "'\r=1+1"
    assert sanitize_csv_cell("\f=CMD|' /C calc'!A0") == "'\f=CMD|' /C calc'!A0"
    assert sanitize_csv_cell("\v+1+1") == "'\v+1+1"
    assert sanitize_csv_cell("\u00a0=CMD|' /C calc'!A0") == "'\u00a0=CMD|' /C calc'!A0"
    assert sanitize_csv_cell("Normal Customer") == "Normal Customer"
    assert sanitize_csv_cell(12500) == "12500"
    assert sanitize_csv_cell(None) == ""
    assert sanitize_log_value("user@test.com\r\nFORGED=1\x00") == "user@test.comFORGED=1"

    csv_bytes = AsyncJobsApplicationService._render_orders_csv(
        [
            {
                "order_number": "ORD-TEST-001",
                "customer_name": "=CMD|' /C calc'!A0",
                "customer_email": "+attacker@evil.test",
                "status": "paid",
                "payment_status": "paid",
                "total_cents": 24500,
                "commission_cents": 245,
            }
        ]
    )
    decoded = csv_bytes.decode("utf-8")
    assert "'=CMD|' /C calc'!A0" in decoded
    assert "'+attacker@evil.test" in decoded


def test_a03_a10_xss_and_unsafe_url_schemes_rejected_across_domains(client: TestClient) -> None:
    # Unit checks for validate_safe_url
    assert (
        validate_safe_url("https://cdn.example.com/a.png", "url") == "https://cdn.example.com/a.png"
    )
    assert (
        validate_safe_url("http://localhost:3000/img.svg", "url") == "http://localhost:3000/img.svg"
    )
    assert validate_safe_url("/images/product-coat.svg", "url", allow_relative=True) == (
        "/images/product-coat.svg"
    )
    assert validate_safe_url("#catalog", "href", allow_anchor=True) == "#catalog"
    assert validate_safe_url("   ", "url") is None

    for bad_url in (
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "//evil.com/steal.svg",
        "https://example.com/ok\r\nX-Injected: 1",
        "https://example.com/null\x00byte",
    ):
        with pytest.raises(ValidationError):
            validate_safe_url(bad_url, "test_url", allow_relative=True, allow_anchor=True)

    with pytest.raises(ValidationError):
        validate_safe_url("#anchor", "image_url", allow_relative=True, allow_anchor=False)

    owner_tok = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_tok}", "X-Company-Slug": "kuro-group"}

    created_product_id: str | None = None
    created_blog_id: str | None = None

    try:
        # Product image_url blocks unsafe schemes
        for bad_img in (
            "javascript:alert(1)",
            "file:///etc/passwd",
            "data:text/html,hi",
            "//evil.com/x.png",
        ):
            bad_prod = client.post(
                "/api/admin/products",
                headers=owner_headers,
                json={
                    "sku": f"XSS-{uuid4().hex[:6].upper()}",
                    "name": "Unsafe Image Product",
                    "price_cents": 1000,
                    "stock_qty": 1,
                    "image_url": bad_img,
                },
            )
            assert bad_prod.status_code == 422, f"Expected 422 for {bad_img}, got {bad_prod.text}"

        # Safe relative image_url succeeds on product create, unsafe PATCH rejected
        ok_prod = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": f"SAFE-{uuid4().hex[:6].upper()}",
                "name": "Safe Image Product",
                "price_cents": 1500,
                "stock_qty": 2,
                "image_url": "/images/product-coat.svg",
            },
        )
        assert ok_prod.status_code == 201, ok_prod.text
        created_product_id = str(ok_prod.json()["id"])
        assert ok_prod.json()["image_url"] == "/images/product-coat.svg"

        bad_prod_patch = client.patch(
            f"/api/admin/products/{created_product_id}",
            headers=owner_headers,
            json={"image_url": "javascript:alert(2)"},
        )
        assert bad_prod_patch.status_code == 422

        # Blog cover_image_url blocks unsafe schemes
        for bad_cover in ("javascript:alert(1)", "file:///etc/passwd", "//evil.com/blog.png"):
            bad_blog = client.post(
                "/api/admin/blog",
                headers=owner_headers,
                json={
                    "slug": f"xss-blog-{uuid4().hex[:6]}",
                    "title": "Unsafe Cover Post",
                    "cover_image_url": bad_cover,
                },
            )
            assert bad_blog.status_code == 422, f"Expected 422 for {bad_cover}, got {bad_blog.text}"

        ok_blog = client.post(
            "/api/admin/blog",
            headers=owner_headers,
            json={
                "slug": f"safe-blog-{uuid4().hex[:6]}",
                "title": "Safe Cover Post",
                "cover_image_url": "/images/blog-retail.svg",
            },
        )
        assert ok_blog.status_code == 201, ok_blog.text
        created_blog_id = str(ok_blog.json()["id"])
        assert ok_blog.json()["cover_image_url"] == "/images/blog-retail.svg"

        bad_blog_patch = client.patch(
            f"/api/admin/blog/{created_blog_id}",
            headers=owner_headers,
            json={"cover_image_url": "data:text/html,<svg onload=alert(1)>"},
        )
        assert bad_blog_patch.status_code == 422

        # Workspace layout header_menu.href blocks unsafe schemes
        layout_resp = client.get("/api/admin/layout", headers=owner_headers)
        assert layout_resp.status_code == 200
        layout = layout_resp.json()
        for bad_href in ("javascript:alert(1)", "file:///etc/passwd", "//evil.com/phish"):
            bad_layout = client.put(
                "/api/admin/layout",
                headers=owner_headers,
                json={
                    "brand_name": layout["brand_name"],
                    "tagline": layout["tagline"],
                    "accent_color": layout["accent_color"],
                    "surface_theme": layout["surface_theme"],
                    "seo_title": layout["seo_title"],
                    "seo_description": layout["seo_description"],
                    "seo_keywords": layout["seo_keywords"],
                    "header_menu": [{"label": "Evil Link", "href": bad_href}],
                    "homepage_blocks": layout["homepage_blocks"],
                    "sidebar_items": layout["sidebar_items"],
                    "dashboard_panels": layout["dashboard_panels"],
                },
            )
            assert bad_layout.status_code == 422, (
                f"Expected 422 for {bad_href}, got {bad_layout.text}"
            )
    finally:
        if created_product_id:
            client.delete(f"/api/admin/products/{created_product_id}", headers=owner_headers)
        if created_blog_id:
            client.delete(f"/api/admin/blog/{created_blog_id}", headers=owner_headers)


def test_a04_a05_security_headers_body_size_limit_and_prod_openapi_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    health = client.get("/api/health/live")
    assert health.status_code == 200
    assert health.headers.get("x-content-type-options") == "nosniff"
    assert health.headers.get("x-frame-options") == "DENY"
    assert health.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    assert health.headers.get("permissions-policy") == "camera=(), microphone=(), geolocation=()"

    # Sensitive API prefixes include Cache-Control: no-store
    owner_tok = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_tok}", "X-Company-Slug": "kuro-group"}
    for path, hdrs in (
        ("/api/admin/products", owner_headers),
        ("/api/auth/me", {"Authorization": f"Bearer {owner_tok}"}),
        ("/api/platform/plans", {}),
        ("/api/public/customer/orders", {"X-Company-Slug": "kuro-group"}),
    ):
        resp = client.get(path, headers=hdrs)
        assert resp.headers.get("cache-control") == "no-store", (
            f"Missing Cache-Control: no-store on {path}"
        )

    # Oversized body (> 2 MiB default) rejected with 413 Payload Too Large + security headers
    oversized_body = b"x" * (get_settings().max_request_body_bytes + 1024)
    too_large = client.post(
        "/api/auth/login",
        content=oversized_body,
        headers={"Content-Type": "application/json"},
    )
    assert too_large.status_code == 413, too_large.text
    assert too_large.headers.get("x-content-type-options") == "nosniff"
    assert too_large.headers.get("x-frame-options") == "DENY"

    # Streamed chunked body (without Content-Length) exceeding limit also rejected with 413
    def _oversized_stream():
        chunk = b"a" * 65536
        for _ in range((get_settings().max_request_body_bytes // len(chunk)) + 2):
            yield chunk

    streamed_too_large = client.post(
        "/api/auth/login",
        content=_oversized_stream(),
        headers={"Content-Type": "application/json"},
    )
    assert streamed_too_large.status_code == 413, streamed_too_large.text
    assert streamed_too_large.headers.get("x-content-type-options") == "nosniff"

    # Production create_app fails closed with default dev secrets
    try:
        monkeypatch.setenv("ENVIRONMENT", "production")
        get_settings.cache_clear()
        with pytest.raises(RuntimeError, match="jwt_secret"):
            create_app()
    finally:
        monkeypatch.delenv("ENVIRONMENT", raising=False)
        get_settings.cache_clear()

    # Production app disables /docs, /redoc and /openapi.json
    try:
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("JWT_SECRET", "prod-super-strong-jwt-signing-secret-0123456789")
        monkeypatch.setenv("PAYMENT_WEBHOOK_SECRET", "prod-super-strong-webhook-secret-0123456789")
        monkeypatch.setenv("ALLOW_SANDBOX_OTP_HINT", "false")
        get_settings.cache_clear()

        prod_app = create_app()
        assert prod_app.docs_url is None
        assert prod_app.redoc_url is None
        assert prod_app.openapi_url is None

        prod_client = TestClient(prod_app)
        assert prod_client.get("/docs").status_code == 404
        assert prod_client.get("/openapi.json").status_code == 404

        # Production disables POST /api/payments/sandbox/simulate -> 403
        sim_blocked = prod_client.post(
            "/api/payments/sandbox/simulate",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "flow_type": "order",
                "reference_id": str(uuid4()),
                "intent_id": f"pi_{uuid4().hex[:10]}",
                "event_type": "payment.succeeded",
                "idempotency_key": f"prod-sim-{uuid4()}",
            },
        )
        assert sim_blocked.status_code == 403, sim_blocked.text
        assert "disabled in production" in sim_blocked.text.lower()
    finally:
        monkeypatch.delenv("ENVIRONMENT", raising=False)
        monkeypatch.delenv("JWT_SECRET", raising=False)
        monkeypatch.delenv("PAYMENT_WEBHOOK_SECRET", raising=False)
        monkeypatch.delenv("ALLOW_SANDBOX_OTP_HINT", raising=False)
        get_settings.cache_clear()


def test_a07_login_rate_limit_and_unknown_email_timing_guard(
    client: TestClient, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.organization.identity.infrastructure import repository as identity_repo_mod

    observed_hashes: list[str] = []
    real_verify = identity_repo_mod.verify_password

    def _spy_verify(password: str, stored_hash: str) -> bool:
        observed_hashes.append(stored_hash)
        return real_verify(password, stored_hash)

    monkeypatch.setattr(identity_repo_mod, "verify_password", _spy_verify)

    target_email = f"bruteforce-{uuid4().hex[:8]}@example.test"
    secret_pw = "NeverLogThisPassword999!"
    max_attempts = get_settings().login_rate_limit_max

    with caplog.at_level(logging.WARNING):
        for _ in range(max_attempts):
            resp = client.post(
                "/api/auth/login",
                json={"email": target_email, "password": secret_pw},
            )
            assert resp.status_code == 401

        blocked = client.post(
            "/api/auth/login",
            json={"email": target_email, "password": secret_pw},
        )
        assert blocked.status_code == 429, blocked.text
        assert "retry-after" in blocked.headers
        assert int(blocked.headers["retry-after"]) >= 1

    assert len(observed_hashes) == max_attempts
    assert all(h == DUMMY_PASSWORD_HASH for h in observed_hashes)

    log_output = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "security.auth.login_failed" in log_output
    assert secret_pw not in log_output

    # Verify log-injection CR/LF characters in email are stripped from warning logs
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        injected_resp = client.post(
            "/api/auth/login",
            json={"email": "attacker@evil.test\r\nFAKE_AUDIT=admin", "password": "wrong"},
        )
        assert injected_resp.status_code == 401
    for rec in caplog.records:
        msg = rec.getMessage()
        assert "\r" not in msg
        assert "\n" not in msg


def test_a04_rate_limiter_bounded_memory_under_key_flood() -> None:
    limiter = SlidingWindowRateLimiter(max_keys=50)
    for idx in range(250):
        allowed, retry_after = limiter.check_and_record(
            "auth_login", f"127.0.0.1:flood-{idx}@example.test", limit=5, window_seconds=60
        )
        assert allowed is True
        assert retry_after == 0
        assert limiter.tracked_key_count <= 50

    assert limiter.tracked_key_count == 50


def test_a07_otp_rate_limit_and_five_attempt_lockout(client: TestClient) -> None:
    lock_email = f"otp-lock-{uuid4().hex[:8]}@example.test"
    flood_email = f"otp-flood-{uuid4().hex[:8]}@example.test"
    kuro_public = {"X-Company-Slug": "kuro-group"}

    try:
        # 1. Request OTP for lock_email
        req = client.post(
            "/api/public/customer/request-code",
            headers=kuro_public,
            json={"email": lock_email},
        )
        assert req.status_code == 200, req.text
        correct_code = str(req.json()["sandbox_otp_hint"])
        wrong_code = "000000" if correct_code != "000000" else "999999"

        # 2. 5 wrong guesses -> 401 each and locks out the OTP challenge in DB
        for _ in range(5):
            bad = client.post(
                "/api/public/customer/verify",
                headers=kuro_public,
                json={"email": lock_email, "code": wrong_code},
            )
            assert bad.status_code == 401, bad.text

        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT failed_attempts, consumed_at "
                        "FROM public.customer_otp_codes "
                        "WHERE lower(email) = lower(:email) "
                        "ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"email": lock_email},
                )
                .mappings()
                .first()
            )
            assert row is not None
            assert int(row["failed_attempts"]) == 5
            assert row["consumed_at"] is not None

        # Immediate 6th attempt hits verify rate limit -> 429
        rate_limited = client.post(
            "/api/public/customer/verify",
            headers=kuro_public,
            json={"email": lock_email, "code": correct_code},
        )
        assert rate_limited.status_code == 429, rate_limited.text
        assert "retry-after" in rate_limited.headers

        # Even after sliding window resets, 6th attempt with CORRECT code STILL fails (401)
        security_rate_limiter.reset()
        locked_out = client.post(
            "/api/public/customer/verify",
            headers=kuro_public,
            json={"email": lock_email, "code": correct_code},
        )
        assert locked_out.status_code == 401, locked_out.text

        # 3. OTP request endpoint rate limit -> 429 after otp_rate_limit_max requests
        otp_limit = get_settings().otp_rate_limit_max
        for _ in range(otp_limit):
            ok_req = client.post(
                "/api/public/customer/request-code",
                headers=kuro_public,
                json={"email": flood_email},
            )
            assert ok_req.status_code == 200, ok_req.text

        throttled = client.post(
            "/api/public/customer/request-code",
            headers=kuro_public,
            json={"email": flood_email},
        )
        assert throttled.status_code == 429, throttled.text
        assert "retry-after" in throttled.headers
    finally:
        with control_session() as conn:
            conn.execute(
                text(
                    "DELETE FROM public.customer_otp_codes "
                    "WHERE lower(email) IN (lower(:e1), lower(:e2))"
                ),
                {"e1": lock_email, "e2": flood_email},
            )


def test_a08_tampered_hmac_webhook_rejected_with_401(client: TestClient) -> None:
    payload = {
        "flow_type": "order",
        "reference_id": str(uuid4()),
        "intent_id": f"pi_{uuid4().hex[:12]}",
        "event_type": "payment.succeeded",
        "idempotency_key": f"tamper-{uuid4()}",
    }
    raw = json.dumps(payload).encode("utf-8")
    valid_sig = SandboxPaymentGateway().sign_webhook_payload(raw)

    # Wrong signature -> 401
    bad_sig = client.post(
        "/api/payments/webhook",
        headers={"X-Company-Slug": "kuro-group", "X-Sandbox-Signature": "0" * 64},
        content=raw,
    )
    assert bad_sig.status_code == 401

    # Tampered body with original signature -> 401
    tampered_raw = json.dumps({**payload, "event_type": "payment.refunded"}).encode("utf-8")
    tampered_resp = client.post(
        "/api/payments/webhook",
        headers={"X-Company-Slug": "kuro-group", "X-Sandbox-Signature": valid_sig},
        content=tampered_raw,
    )
    assert tampered_resp.status_code == 401


def test_seeded_products_and_blog_posts_have_local_svg_visuals(client: TestClient) -> None:
    kuro_portal = client.get("/api/portal", headers={"X-Company-Slug": "kuro-group"})
    assert kuro_portal.status_code == 200, kuro_portal.text
    kuro_body = kuro_portal.json()
    kuro_products = {p["sku"]: p["image_url"] for p in kuro_body["products"]}
    assert kuro_products.get("KURO-SHL-01") == "/images/product-coat.svg"
    assert kuro_products.get("KURO-ACC-04") == "/images/product-tote.svg"
    kuro_blogs = {b["slug"]: b["cover_image_url"] for b in kuro_body["blog_posts"]}
    assert kuro_blogs.get("launch-multi-branch-platform") == "/images/blog-retail.svg"

    volt_portal = client.get("/api/portal", headers={"X-Company-Slug": "volt-labs"})
    assert volt_portal.status_code == 200, volt_portal.text
    volt_body = volt_portal.json()
    volt_products = {p["sku"]: p["image_url"] for p in volt_body["products"]}
    assert volt_products.get("VOLT-KB-75") == "/images/product-keyboard.svg"
    assert volt_products.get("VOLT-DAC-01") == "/images/product-dac.svg"
    volt_blogs = {b["slug"]: b["cover_image_url"] for b in volt_body["blog_posts"]}
    assert volt_blogs.get("launch-multi-branch-platform") == "/images/blog-hardware.svg"
