from __future__ import annotations


class AgentMemError(Exception):
    status_code = 500
    code = "internal_error"


class NotFoundError(AgentMemError):
    status_code = 404
    code = "not_found"


class ValidationFailedError(AgentMemError):
    status_code = 422
    code = "validation_failed"


class PolicyRejectedError(ValidationFailedError):
    code = "policy_rejected"


class ConflictError(AgentMemError):
    status_code = 409
    code = "conflict"


class ForbiddenScopeError(AgentMemError):
    status_code = 403
    code = "scope_forbidden"


class AuthenticationError(AgentMemError):
    status_code = 401
    code = "unauthorized"


class RateLimitedError(AgentMemError):
    status_code = 429
    code = "rate_limited"

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"too many requests for this project; retry in {retry_after:.2f} seconds")
        self.retry_after = retry_after


class ProviderNotConfiguredError(AgentMemError):
    status_code = 503
    code = "provider_not_configured"


class ProviderError(AgentMemError):
    status_code = 502
    code = "provider_error"

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class ErasedContentError(AgentMemError):
    status_code = 409
    code = "erased_content"


class CancelledError(AgentMemError):
    status_code = 409
    code = "cancelled"
