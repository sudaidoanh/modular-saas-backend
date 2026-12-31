from __future__ import annotations

import threading
from typing import Protocol
from uuid import UUID

from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class CompanyContextResolver(Protocol):
    def get_company_by_slug(self, slug: str) -> CompanyContext | None: ...

    def list_active_company_slugs(self) -> list[str]: ...


class OutboxRuntimePort(Protocol):
    def process_single_event(self, company_ctx: CompanyContext, event_id: UUID) -> bool: ...

    def process_pending_events(self, company_ctx: CompanyContext, limit: int) -> int: ...

    def relay_pending_events(
        self,
        company_ctx: CompanyContext,
        *,
        max_batch: int = 10,
        retry_backoff_seconds: int = 30,
        target_event_id: str | None = None,
    ) -> dict[str, int]: ...


class PrincipalLookupPort(Protocol):
    def load_principal_by_user_id(self, user_id: UUID) -> AuthPrincipal | None: ...


_lock = threading.RLock()
_company_context_resolver: CompanyContextResolver | None = None
_outbox_runtime_port: OutboxRuntimePort | None = None
_principal_lookup_port: PrincipalLookupPort | None = None


def register_company_context_resolver(resolver: CompanyContextResolver) -> None:
    global _company_context_resolver
    with _lock:
        _company_context_resolver = resolver


def get_company_context_resolver() -> CompanyContextResolver:
    with _lock:
        resolver = _company_context_resolver
    if resolver is None:
        raise RuntimeError(
            "CompanyContextResolver is not registered; call wire_shared_kernel_gateways() first"
        )
    return resolver


def register_outbox_runtime_port(port: OutboxRuntimePort) -> None:
    global _outbox_runtime_port
    with _lock:
        _outbox_runtime_port = port


def get_outbox_runtime_port() -> OutboxRuntimePort:
    with _lock:
        port = _outbox_runtime_port
    if port is None:
        raise RuntimeError(
            "OutboxRuntimePort is not registered; call wire_shared_kernel_gateways() first"
        )
    return port


def register_principal_lookup_port(port: PrincipalLookupPort) -> None:
    global _principal_lookup_port
    with _lock:
        _principal_lookup_port = port


def get_principal_lookup_port() -> PrincipalLookupPort:
    with _lock:
        port = _principal_lookup_port
    if port is None:
        raise RuntimeError(
            "PrincipalLookupPort is not registered; call wire_shared_kernel_gateways() first"
        )
    return port


def is_gateway_registry_wired() -> bool:
    with _lock:
        return (
            _company_context_resolver is not None
            and _outbox_runtime_port is not None
            and _principal_lookup_port is not None
        )


def reset_gateway_registry() -> None:
    global _company_context_resolver, _outbox_runtime_port, _principal_lookup_port
    with _lock:
        _company_context_resolver = None
        _outbox_runtime_port = None
        _principal_lookup_port = None
