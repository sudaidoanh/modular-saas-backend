from __future__ import annotations

from dataclasses import dataclass

from app.shared_kernel.domain.constants import CloudProviderKind
from app.shared_kernel.domain.ports import ObjectStoragePort, QueuePort, SecretProviderPort
from app.shared_kernel.infrastructure.cache.redis_client import get_redis_client
from app.shared_kernel.infrastructure.cloud.aws_floci_adapters import (
    AwsFlociObjectStorageAdapter,
    AwsFlociQueueAdapter,
    AwsFlociSecretProviderAdapter,
)
from app.shared_kernel.infrastructure.cloud.azure_floci_adapters import (
    AzureFlociObjectStorageAdapter,
    AzureFlociQueueAdapter,
    AzureFlociSecretProviderAdapter,
)
from app.shared_kernel.infrastructure.cloud.local_adapters import (
    LocalObjectStorageAdapter,
    LocalQueueAdapter,
    LocalSecretProviderAdapter,
)
from app.shared_kernel.infrastructure.cloud.redis_queue_adapter import RedisQueueAdapter
from app.shared_kernel.infrastructure.config import Settings, get_settings


@dataclass(frozen=True)
class CloudServices:
    provider: str
    storage: ObjectStoragePort
    queue: QueuePort
    secrets: SecretProviderPort


def _build_local_or_redis_queue(cfg: Settings) -> QueuePort:
    backend = cfg.queue_backend.strip().lower()
    if backend not in {"local", "redis", "auto"}:
        raise ValueError(
            f"Unsupported QUEUE_BACKEND={cfg.queue_backend!r} "
            "(expected 'local', 'redis', or 'auto')"
        )
    if backend == "redis":
        client = get_redis_client()
        if client is None:
            raise RuntimeError("QUEUE_BACKEND=redis requires REDIS_URL to be configured")
        return RedisQueueAdapter(client, key_prefix=cfg.redis_key_prefix)
    if backend == "auto":
        client = get_redis_client()
        if client is not None:
            return RedisQueueAdapter(client, key_prefix=cfg.redis_key_prefix)
    return LocalQueueAdapter(cfg.local_storage_dir)


def build_cloud_services(settings: Settings | None = None) -> CloudServices:
    cfg = settings or get_settings()
    provider = cfg.cloud_provider.strip().lower()
    if provider == CloudProviderKind.AWS_FLOCI.value:
        return CloudServices(
            provider=CloudProviderKind.AWS_FLOCI.value,
            storage=AwsFlociObjectStorageAdapter(cfg),
            queue=AwsFlociQueueAdapter(cfg),
            secrets=AwsFlociSecretProviderAdapter(cfg),
        )
    if provider == CloudProviderKind.AZURE_FLOCI.value:
        return CloudServices(
            provider=CloudProviderKind.AZURE_FLOCI.value,
            storage=AzureFlociObjectStorageAdapter(cfg),
            queue=AzureFlociQueueAdapter(cfg),
            secrets=AzureFlociSecretProviderAdapter(cfg),
        )
    return CloudServices(
        provider=CloudProviderKind.LOCAL.value,
        storage=LocalObjectStorageAdapter(cfg.local_storage_dir),
        queue=_build_local_or_redis_queue(cfg),
        secrets=LocalSecretProviderAdapter(),
    )
