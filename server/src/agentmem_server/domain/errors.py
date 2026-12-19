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


class ConflictError(AgentMemError):
    status_code = 409
    code = "conflict"


class ForbiddenScopeError(AgentMemError):
    status_code = 403
    code = "scope_forbidden"


class AuthenticationError(AgentMemError):
    status_code = 401
    code = "unauthorized"


class ProviderNotConfiguredError(AgentMemError):
    status_code = 503
    code = "provider_not_configured"


class ProviderError(AgentMemError):
    status_code = 502
    code = "provider_error"


class ErasedContentError(AgentMemError):
    status_code = 409
    code = "erased_content"
