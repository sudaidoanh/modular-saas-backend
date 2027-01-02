from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.shared_kernel.domain.constants import CloudProviderKind

DEV_DEFAULT_JWT_SECRET = "dev-modular-saas-jwt-secret-change-in-prod"
DEV_DEFAULT_PAYMENT_WEBHOOK_SECRET = "dev-sandbox-hmac-secret-2026"
MIN_PRODUCTION_SECRET_LENGTH = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "development"
    bootstrap_on_startup: bool = True
    log_level: str = "INFO"
    log_format: str = "json"
    trust_gateway_request_id: bool = True
    trusted_gateway_ips: str = "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,testclient"
    gateway_request_id_headers: str = "X-Request-ID,X-Correlation-ID,CF-Ray,X-Amzn-Trace-Id"
    max_request_body_bytes: int = 2_097_152
    rate_limit_enabled: bool = True
    login_rate_limit_max: int = 10
    otp_rate_limit_max: int = 5
    otp_max_failed_attempts: int = 5

    admin_database_url: str = (
        "postgresql+psycopg://msb_admin:msb_admin_dev_password@localhost:5439/modular_saas"
    )
    owner_database_url: str = (
        "postgresql+psycopg://msb_owner:msb_owner_dev_password@localhost:5439/modular_saas"
    )
    app_database_url: str = (
        "postgresql+psycopg://app_runtime:app_runtime_dev_password@localhost:5439/modular_saas"
    )
    app_read_database_url: str | None = None
    owner_read_database_url: str | None = None
    redis_url: str | None = None
    redis_key_prefix: str = "msb"
    redis_max_connections: int = 50
    redis_socket_timeout_seconds: float = 1.0
    cache_ttl_company_seconds: int = 60
    cache_ttl_principal_seconds: int = 30
    cache_ttl_workspace_seconds: int = 60
    cache_ttl_portal_seconds: int = 30

    db_pool_size: int = 15
    db_max_overflow: int = 25
    db_read_pool_size: int = 20
    db_read_max_overflow: int = 30
    db_admin_pool_size: int = 3
    db_admin_max_overflow: int = 5
    db_owner_pool_size: int = 5
    db_owner_max_overflow: int = 10
    db_pool_timeout: int = 30
    db_pool_recycle: int = 1800
    db_pool_pre_ping: bool = True

    jwt_secret: str = DEV_DEFAULT_JWT_SECRET
    jwt_expire_minutes: int = 480
    payment_webhook_secret: str = DEV_DEFAULT_PAYMENT_WEBHOOK_SECRET
    allow_sandbox_otp_hint: bool = True

    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_from: str = "noreply@modular-saas.localhost"
    mailpit_ui_url: str = "http://localhost:8025"

    outbox_auto_dispatch: bool = True
    outbox_min_queues: int = 1
    outbox_max_queues: int = 8
    outbox_scale_up_depth_threshold: int = 4
    outbox_scale_up_latency_ms: float = 250.0
    outbox_scale_down_idle_seconds: float = 30.0

    cloud_provider: str = CloudProviderKind.LOCAL.value
    queue_backend: str = "local"
    local_storage_dir: str = ".local_storage"

    aws_endpoint_url: str = "http://localhost:4566"
    aws_region: str = "ap-southeast-1"
    aws_access_key_id: str = "test"
    aws_secret_access_key: str = "test"
    aws_uploads_bucket: str = "floci-demo-uploads"
    aws_exports_bucket: str = "floci-demo-exports"
    aws_fast_queue_name: str = "floci-demo-relay-fast"
    aws_batch_queue_name: str = "floci-demo-pdf-batch"
    aws_jwt_secret_name: str = "floci-demo/auth/jwt-signing-key"

    azure_endpoint_url: str = "https://localhost:4577"
    azure_ca_cert_path: str = str(
        Path(__file__).resolve().parents[4]
        / "Simulator"
        / "Floci-for-azure"
        / "certs"
        / "floci-az.crt"
    )
    azure_subscription_id: str = "00000000-0000-0000-0000-000000000000"
    azure_resource_group: str = "flociaze2e-rg"
    azure_storage_account: str = "flociaze2e01st"
    azure_key_vault_name: str = "flociaze2e01-kv"
    azure_servicebus_namespace: str = "sb-flociaze2e-01"


def validate_production_security(settings: Settings) -> None:
    """Fail-closed validation preventing insecure dev defaults in production (OWASP A02/A05)."""
    if settings.environment.strip().lower() != "production":
        return

    jwt_secret = settings.jwt_secret.strip()
    if jwt_secret == DEV_DEFAULT_JWT_SECRET or len(jwt_secret) < MIN_PRODUCTION_SECRET_LENGTH:
        raise RuntimeError(
            "Production security error: jwt_secret must be a non-default secret "
            f"of at least {MIN_PRODUCTION_SECRET_LENGTH} characters"
        )

    webhook_secret = settings.payment_webhook_secret.strip()
    if (
        webhook_secret == DEV_DEFAULT_PAYMENT_WEBHOOK_SECRET
        or len(webhook_secret) < MIN_PRODUCTION_SECRET_LENGTH
    ):
        raise RuntimeError(
            "Production security error: payment_webhook_secret must be a non-default secret "
            f"of at least {MIN_PRODUCTION_SECRET_LENGTH} characters"
        )

    if settings.allow_sandbox_otp_hint:
        raise RuntimeError(
            "Production security error: allow_sandbox_otp_hint must be False in production"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
