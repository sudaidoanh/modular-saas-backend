from __future__ import annotations

from dataclasses import dataclass

from app.shared_kernel.domain.constants import CloudProviderKind
from app.shared_kernel.domain.ports import ObjectStoragePort, QueuePort, SecretProviderPort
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
from app.shared_kernel.infrastructure.config import Settings, get_settings


@dataclass(frozen=True)
class CloudServices:
    provider: str
    storage: ObjectStoragePort
    queue: QueuePort
    secrets: SecretProviderPort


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
        queue=LocalQueueAdapter(cfg.local_storage_dir),
        secrets=LocalSecretProviderAdapter(),
    )
