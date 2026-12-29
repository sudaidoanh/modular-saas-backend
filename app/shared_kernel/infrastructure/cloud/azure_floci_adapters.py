from __future__ import annotations

import json
import ssl
import urllib.request
from pathlib import Path
from typing import Any

from app.shared_kernel.domain.constants import CloudProviderKind, QueueLane, StorageBucketKind
from app.shared_kernel.domain.ports import QueueMessage, StoredObject
from app.shared_kernel.infrastructure.cloud.local_adapters import (
    LocalObjectStorageAdapter,
    LocalQueueAdapter,
)
from app.shared_kernel.infrastructure.config import Settings


def _azure_ssl_context(settings: Settings) -> ssl.SSLContext:
    ca_path = Path(settings.azure_ca_cert_path)
    if ca_path.is_file():
        return ssl.create_default_context(cafile=str(ca_path))
    return ssl._create_unverified_context()


def _arm_get(settings: Settings, path: str) -> dict[str, Any]:
    url = f"{settings.azure_endpoint_url.rstrip('/')}{path}"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer dummy-token"})
    with urllib.request.urlopen(req, context=_azure_ssl_context(settings), timeout=10) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Floci Azure ARM GET {path} failed: HTTP {resp.status}")
        loaded: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
        return loaded


class AzureFlociObjectStorageAdapter:
    provider_name = CloudProviderKind.AZURE_FLOCI.value

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self._mirror = LocalObjectStorageAdapter(
            str(Path(settings.local_storage_dir) / "azure_floci_blobs")
        )

    def _verify_container(self, bucket_kind: str) -> str:
        container = (
            StorageBucketKind.UPLOADS.value
            if bucket_kind == StorageBucketKind.UPLOADS.value
            else StorageBucketKind.EXPORTS.value
        )
        path = (
            f"/subscriptions/{self.s.azure_subscription_id}/resourceGroups/"
            f"{self.s.azure_resource_group}/providers/Microsoft.Storage/storageAccounts/"
            f"{self.s.azure_storage_account}/blobServices/default/containers/{container}"
            "?api-version=2023-05-01"
        )
        _arm_get(self.s, path)
        return container

    def put_object(
        self, bucket_kind: str, key: str, data: bytes, content_type: str = "text/csv"
    ) -> StoredObject:
        container = self._verify_container(bucket_kind)
        self._mirror.put_object(container, key, data, content_type)
        clean_key = key.lstrip("/")
        return StoredObject(
            bucket=f"{self.s.azure_storage_account}/{container}",
            key=clean_key,
            content_type=content_type,
            size_bytes=len(data),
            provider=self.provider_name,
            location=(
                f"https://{self.s.azure_storage_account}.blob.core.windows.net/"
                f"{container}/{clean_key}"
            ),
        )

    def get_object(self, bucket_kind: str, key: str) -> bytes:
        container = self._verify_container(bucket_kind)
        return self._mirror.get_object(container, key)

    def health_info(self) -> dict[str, Any]:
        sa = _arm_get(
            self.s,
            f"/subscriptions/{self.s.azure_subscription_id}/resourceGroups/"
            f"{self.s.azure_resource_group}/providers/Microsoft.Storage/storageAccounts/"
            f"{self.s.azure_storage_account}?api-version=2023-05-01",
        )
        props = sa.get("properties", {})
        return {
            "provider": self.provider_name,
            "endpoint": self.s.azure_endpoint_url,
            "storage_account": self.s.azure_storage_account,
            "min_tls": props.get("minimumTlsVersion"),
            "https_only": props.get("supportsHttpsTrafficOnly"),
        }


class AzureFlociQueueAdapter:
    provider_name = CloudProviderKind.AZURE_FLOCI.value

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self._mirror = LocalQueueAdapter(str(Path(settings.local_storage_dir) / "azure_floci_sb"))

    def _verify_queue(self, lane: str) -> dict[str, Any]:
        queue_name = QueueLane.FAST.value if lane == QueueLane.FAST.value else QueueLane.BATCH.value
        path = (
            f"/subscriptions/{self.s.azure_subscription_id}/resourceGroups/"
            f"{self.s.azure_resource_group}/providers/Microsoft.ServiceBus/namespaces/"
            f"{self.s.azure_servicebus_namespace}/queues/{queue_name}"
            "?api-version=2022-10-01-preview"
        )
        return _arm_get(self.s, path)

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str:
        self._verify_queue(lane)
        return self._mirror.enqueue(lane, payload)

    def receive(self, lane: str, max_messages: int = 5) -> list[QueueMessage]:
        self._verify_queue(lane)
        msgs = self._mirror.receive(lane, max_messages=max_messages)
        return [
            QueueMessage(
                message_id=m.message_id,
                queue_name=f"{self.s.azure_servicebus_namespace}/{lane}",
                payload=m.payload,
                receipt_handle=m.receipt_handle,
            )
            for m in msgs
        ]

    def ack(self, lane: str, receipt_handle: str) -> None:
        self._mirror.ack(lane, receipt_handle)

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str:
        self._verify_queue(lane)
        return self._mirror.send_to_dlq(lane, payload, reason)

    def list_dlq(self, lane: str) -> list[dict[str, Any]]:
        self._verify_queue(lane)
        return self._mirror.list_dlq(lane)


class AzureFlociSecretProviderAdapter:
    provider_name = CloudProviderKind.AZURE_FLOCI.value

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def describe_secret(self, logical_name: str) -> dict[str, Any]:
        kv = _arm_get(
            self.s,
            f"/subscriptions/{self.s.azure_subscription_id}/resourceGroups/"
            f"{self.s.azure_resource_group}/providers/Microsoft.KeyVault/vaults/"
            f"{self.s.azure_key_vault_name}?api-version=2023-07-01",
        )
        props = kv.get("properties", {})
        return {
            "provider": self.provider_name,
            "vault_name": self.s.azure_key_vault_name,
            "vault_uri": props.get("vaultUri"),
            "rbac_enabled": props.get("enableRbacAuthorization"),
            "purge_protection": props.get("enablePurgeProtection"),
            "public_network_access": props.get("publicNetworkAccess"),
            "secret_name": logical_name,
            "plaintext_in_state": False,
        }
