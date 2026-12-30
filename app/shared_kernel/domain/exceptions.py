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


class AuthorizationError(DomainError):
    """Raised when an action is forbidden by security or environment policy."""


class TenantIsolationError(DomainError):
    """Raised by the fail-closed PostgreSQL session guard."""


class InvalidWebhookSignatureError(DomainError):
    """Raised when sandbox payment webhook HMAC-SHA256 verification fails."""


class RateLimitError(DomainError):
    """Raised when a caller exceeds a sliding-window rate limit."""

    def __init__(self, message: str, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))
