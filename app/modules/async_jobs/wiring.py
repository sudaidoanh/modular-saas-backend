from __future__ import annotations

from app.modules.async_jobs.application.service import AsyncJobsApplicationService
from app.modules.async_jobs.domain.ports import AsyncJobsRepositoryPort
from app.modules.async_jobs.infrastructure.repository import SqlAlchemyAsyncJobsRepository
from app.shared_kernel.domain.ports import CloudServicesPort, MailPort, RequestContextPort
from app.shared_kernel.wiring import (
    get_cloud_services_port,
    get_mail_port,
    get_request_context_port,
)

__all__ = [
    "build_async_jobs_service",
    "get_async_jobs_repository_port",
]


def get_async_jobs_repository_port() -> AsyncJobsRepositoryPort:
    return SqlAlchemyAsyncJobsRepository()


def build_async_jobs_service(
    cloud: CloudServicesPort | None = None,
    mail: MailPort | None = None,
    jobs: AsyncJobsRepositoryPort | None = None,
    request_ctx: RequestContextPort | None = None,
) -> AsyncJobsApplicationService:
    return AsyncJobsApplicationService(
        jobs=jobs if jobs is not None else get_async_jobs_repository_port(),
        cloud=cloud if cloud is not None else get_cloud_services_port(),
        mail=mail if mail is not None else get_mail_port(),
        request_ctx=request_ctx if request_ctx is not None else get_request_context_port(),
    )
