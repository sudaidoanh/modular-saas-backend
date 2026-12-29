class DomainError(Exception):
    """Base domain exception."""


class NotFoundError(DomainError):
    """Raised when a requested aggregate/entity is missing."""


class ConflictError(DomainError):
    """Raised on duplicate slugs, SKUs, or uniqueness conflicts."""


class ValidationError(DomainError):
    """Raised when business invariants fail."""


class AuthenticationError(DomainError):
    """Raised on invalid credentials or expired/corrupt JWT."""


class ForbiddenRoleError(DomainError):
    """Raised when a principal lacks required RBAC permission."""


class TenantIsolationError(DomainError):
    """Raised by the fail-closed PostgreSQL session guard."""


class InvalidWebhookSignatureError(DomainError):
    """Raised when sandbox payment webhook HMAC-SHA256 verification fails."""
