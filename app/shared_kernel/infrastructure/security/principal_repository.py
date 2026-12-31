from __future__ import annotations

from uuid import UUID

from app.shared_kernel.domain.gateway_registry import get_principal_lookup_port
from app.shared_kernel.domain.value_objects import AuthPrincipal


class SqlAlchemyPrincipalRepository:
    def load_principal(self, user_id: UUID) -> AuthPrincipal | None:
        return get_principal_lookup_port().load_principal_by_user_id(user_id)
