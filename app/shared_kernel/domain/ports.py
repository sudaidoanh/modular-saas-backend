from __future__ import annotations

from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from app.shared_kernel.domain.value_objects import AuthPrincipal


class TransactionHandle(Protocol):
    """Opaque transaction handle satisfied structurally by SQLAlchemy Connection.

    Infrastructure repositories must narrow this handle via
    ``narrow_connection(conn)`` (which verifies ``isinstance(conn, Connection)``
    and raises ``TypeError`` otherwise) rather than relying on ``isinstance``
    against this protocol.
    """

    @property
    def info(self) -> dict[Any, Any]: ...


@dataclass(frozen=True)
class StoredObject:
    bucket: str
    key: str
    content_type: str
    size_bytes: int
    provider: str
    location: str


@dataclass(frozen=True)
class QueueMessage:
    message_id: str
    queue_name: str
    payload: dict[str, Any]
    receipt_handle: str
    receive_count: int = 1


@runtime_checkable
class ObjectStoragePort(Protocol):
    provider_name: str

    def put_object(
        self, bucket_kind: str, key: str, data: bytes, content_type: str = "text/csv"
    ) -> StoredObject: ...

    def get_object(self, bucket_kind: str, key: str) -> bytes: ...

    def health_info(self) -> dict[str, Any]: ...


@runtime_checkable
class QueuePort(Protocol):
    provider_name: str

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str: ...

    def receive(self, lane: str, max_messages: int = 5) -> list[QueueMessage]: ...

    def ack(self, lane: str, receipt_handle: str) -> None: ...

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str: ...

    def list_dlq(self, lane: str) -> list[dict[str, Any]]: ...


@runtime_checkable
class SecretProviderPort(Protocol):
    provider_name: str

    def describe_secret(self, logical_name: str) -> dict[str, Any]: ...


@runtime_checkable
class CloudServicesPort(Protocol):
    @property
    def provider(self) -> str: ...

    @property
    def storage(self) -> ObjectStoragePort: ...

    @property
    def queue(self) -> QueuePort: ...

    @property
    def secrets(self) -> SecretProviderPort: ...


@runtime_checkable
class MailPort(Protocol):
    def send_email(
        self,
        to_email: str,
        subject: str,
        body_text: str,
        html_body: str | None = None,
    ) -> dict[str, Any]: ...


@runtime_checkable
class PaymentGatewayPort(Protocol):
    def sign_webhook_payload(self, raw_body: bytes) -> str: ...

    def verify_webhook_signature(self, raw_body: bytes, signature: str) -> bool: ...


@runtime_checkable
class NotificationHubPort(Protocol):
    def publish(
        self,
        channel: str,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]: ...

    def publish_platform(
        self,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]: ...

    def publish_tenant(
        self,
        company_slug: str,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]: ...

    def list_notifications(
        self,
        channel: str,
        limit: int = 30,
        *,
        user_id: str | None = None,
        role: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def mark_all_read(self, channel: str) -> int: ...

    def unread_count(
        self,
        channel: str,
        *,
        user_id: str | None = None,
        role: str | None = None,
    ) -> int: ...

    def connection_stats(self) -> dict[str, int]: ...

    def evict_user(
        self,
        user_id: str,
        code: int = 4401,
        reason: str = "Session expired or revoked",
    ) -> int: ...

    def update_user_expiry(self, user_id: str, expires_at: datetime | None) -> int: ...

    def get_pubsub_status(self) -> dict[str, Any]: ...


@runtime_checkable
class RequestContextPort(Protocol):
    def get_request_id(self) -> str | None: ...

    def get_company_slug(self) -> str | None: ...

    def get_actor_email(self) -> str | None: ...

    def sanitize_or_generate_request_id(self, raw: str | None) -> str: ...

    def bind_request_context(
        self,
        *,
        request_id: str | None = None,
        company_slug: str | None = None,
        actor_email: str | None = None,
    ) -> AbstractContextManager[str]: ...


@runtime_checkable
class CacheServicePort(Protocol):
    def get_json(self, namespace: str, key: str) -> Any | None: ...

    def set_json(self, namespace: str, key: str, value: Any, *, ttl_seconds: int) -> bool: ...

    def delete(self, namespace: str, key: str) -> None: ...

    def delete_pattern(self, namespace: str, pattern: str) -> int: ...

    def get_metrics(self, *, connected: bool | None = None) -> dict[str, Any]: ...


@runtime_checkable
class RateLimiterPort(Protocol):
    @property
    def backend_name(self) -> str: ...

    def check_and_record(
        self,
        bucket: str,
        key: str,
        limit: int,
        window_seconds: int = 60,
    ) -> tuple[bool, int]: ...


@runtime_checkable
class TokenServicePort(Protocol):
    def create_access_token(self, principal: AuthPrincipal) -> str: ...

    def decode_access_token(self, token: str) -> AuthPrincipal: ...

    def create_customer_portal_token(
        self,
        company_slug: str,
        email: str,
        expire_minutes: int = 60,
    ) -> str: ...

    def decode_customer_portal_token(self, token: str) -> tuple[str, str]: ...


@runtime_checkable
class OutboxQueueMetricsPort(Protocol):
    def enqueue(
        self,
        company_slug: str,
        event_id: str | None = None,
        *,
        request_id: str | None = None,
    ) -> str: ...

    def dispatch_if_enabled(
        self,
        company_slug: str,
        event_id: str | None = None,
        *,
        request_id: str | None = None,
    ) -> str | None: ...

    def get_metrics(self, include_company_details: bool = False) -> dict[str, Any]: ...


@runtime_checkable
class MigrationRunnerPort(Protocol):
    def get_migration_status(self) -> dict[str, Any]: ...

    def run_control_migrations(self) -> dict[str, Any]: ...

    def run_all_migrations(self, *, acquire_lock: bool = True) -> dict[str, Any]: ...


@runtime_checkable
class PrincipalRepositoryPort(Protocol):
    def load_principal(self, user_id: UUID) -> AuthPrincipal | None: ...


@runtime_checkable
class AppSettingsPort(Protocol):
    @property
    def environment(self) -> str: ...

    @property
    def rate_limit_enabled(self) -> bool: ...

    @property
    def login_rate_limit_max(self) -> int: ...

    @property
    def otp_rate_limit_max(self) -> int: ...

    @property
    def otp_max_failed_attempts(self) -> int: ...

    @property
    def allow_sandbox_otp_hint(self) -> bool: ...

    @property
    def aws_jwt_secret_name(self) -> str: ...

    @property
    def mailpit_ui_url(self) -> str: ...

    @property
    def cache_ttl_company_seconds(self) -> int: ...

    @property
    def cache_ttl_principal_seconds(self) -> int: ...

    @property
    def cache_ttl_workspace_seconds(self) -> int: ...

    @property
    def cache_ttl_portal_seconds(self) -> int: ...

    @property
    def cloud_provider(self) -> str: ...

    @property
    def queue_backend(self) -> str: ...

    @property
    def jwt_expire_minutes(self) -> int: ...
