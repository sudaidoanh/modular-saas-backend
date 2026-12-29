from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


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


class ObjectStoragePort(Protocol):
    provider_name: str

    def put_object(
        self, bucket_kind: str, key: str, data: bytes, content_type: str = "text/csv"
    ) -> StoredObject: ...

    def get_object(self, bucket_kind: str, key: str) -> bytes: ...

    def health_info(self) -> dict[str, Any]: ...


class QueuePort(Protocol):
    provider_name: str

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str: ...

    def receive(self, lane: str, max_messages: int = 5) -> list[QueueMessage]: ...

    def ack(self, lane: str, receipt_handle: str) -> None: ...

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str: ...

    def list_dlq(self, lane: str) -> list[dict[str, Any]]: ...


class SecretProviderPort(Protocol):
    provider_name: str

    def describe_secret(self, logical_name: str) -> dict[str, Any]: ...


class MailPort(Protocol):
    def send_email(
        self,
        to_email: str,
        subject: str,
        body_text: str,
        html_body: str | None = None,
    ) -> dict[str, Any]: ...


class PaymentGatewayPort(Protocol):
    def sign_webhook_payload(self, raw_body: bytes) -> str: ...

    def verify_webhook_signature(self, raw_body: bytes, signature: str) -> bool: ...
