from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.shared_kernel.domain.constants import CloudProviderKind


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    admin_database_url: str = (
        "postgresql+psycopg://msb_admin:msb_admin_dev_password@localhost:5439/modular_saas"
    )
    app_database_url: str = (
        "postgresql+psycopg://app_runtime:app_runtime_dev_password@localhost:5439/modular_saas"
    )

    jwt_secret: str = "dev-modular-saas-jwt-secret-change-in-prod"
    jwt_expire_minutes: int = 480
    payment_webhook_secret: str = "dev-sandbox-hmac-secret-2026"
    allow_sandbox_otp_hint: bool = True

    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_from: str = "noreply@modular-saas.localhost"
    mailpit_ui_url: str = "http://localhost:8025"

    cloud_provider: str = CloudProviderKind.LOCAL.value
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


@lru_cache
def get_settings() -> Settings:
    return Settings()
