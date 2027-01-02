from __future__ import annotations

from dataclasses import dataclass

import redis

from app.shared_kernel.domain.constants import CloudProviderKind
from app.shared_kernel.domain.ports import ObjectStoragePort, QueuePort, SecretProviderPort
from app.shared_kernel.infrastructure.cache.redis_client import (
    create_redis_client_for_settings,
)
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


def _is_redis_client_reachable(client: redis.Redis) -> bool:
    try:
        return bool(client.ping())
    except Exception:
        return False


def _build_local_or_redis_queue(cfg: Settings) -> QueuePort:
    backend = cfg.queue_backend.strip().lower()
    if backend not in {"local", "redis", "auto"}:
        raise ValueError(
            f"Unsupported QUEUE_BACKEND={cfg.queue_backend!r} "
            "(expected 'local', 'redis', or 'auto')"
        )
    if backend == "redis":
        if not (cfg.redis_url or "").strip():
            raise RuntimeError("QUEUE_BACKEND=redis requires REDIS_URL to be configured")
        client = create_redis_client_for_settings(cfg)
        if client is None or not _is_redis_client_reachable(client):
            raise RuntimeError("QUEUE_BACKEND=redis requires a reachable Redis server")
        return RedisQueueAdapter(client, key_prefix=cfg.redis_key_prefix)
    if backend == "auto":
        client = create_redis_client_for_settings(cfg)
        if client is not None and _is_redis_client_reachable(client):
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
