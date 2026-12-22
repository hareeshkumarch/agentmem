from __future__ import annotations

import logging
import math
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from agentmem_server.domain.errors import AgentMemError, ProviderError, RateLimitedError, ValidationFailedError
from agentmem_server.domain.models import Model

logger = logging.getLogger("agentmem")


class ErrorDetail(Model):
    location: list[str]
    message: str
    type: str


class ErrorInfo(Model):
    code: str
    message: str
    details: list[ErrorDetail] | None = None
    retryable: bool | None = None


class ErrorResponse(Model):
    error: ErrorInfo


class CodedHTTPError(HTTPException):
    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(status_code, detail)
        self.code = code


def _error_statuses(error: type[AgentMemError]) -> set[int]:
    return {error.status_code}.union(*(_error_statuses(child) for child in error.__subclasses__()))


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorResponse, "description": HTTPStatus(status).phrase}
    for status in sorted(_error_statuses(AgentMemError) | {ValidationFailedError.status_code})
}


def _body(
    code: str, message: str, details: list[ErrorDetail] | None = None, retryable: bool | None = None
) -> dict[str, Any]:
    return ErrorResponse(error=ErrorInfo(code=code, message=message, details=details, retryable=retryable)).model_dump(
        mode="json", exclude_none=True
    )


def _status_code_name(status_code: int) -> str:
    try:
        phrase = HTTPStatus(status_code).phrase
    except ValueError:
        phrase = "http error"
    return "_".join(phrase.casefold().replace("-", " ").split())


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AgentMemError)
    async def handle_domain_error(request: Request, exc: AgentMemError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.warning("request to %s failed: %s", request.url.path, exc.code)
        headers = {"Retry-After": str(math.ceil(exc.retry_after))} if isinstance(exc, RateLimitedError) else None
        retryable = exc.retryable if isinstance(exc, ProviderError) else None
        return JSONResponse(
            status_code=exc.status_code, content=_body(exc.code, str(exc), retryable=retryable), headers=headers
        )

    @app.exception_handler(RequestValidationError)
    async def handle_invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            ErrorDetail(location=[str(part) for part in item["loc"]], message=str(item["msg"]), type=str(item["type"]))
            for item in exc.errors()
        ]
        message = "; ".join(f"{'.'.join(detail.location)}: {detail.message}" for detail in details)
        return JSONResponse(
            status_code=ValidationFailedError.status_code,
            content=_body(ValidationFailedError.code, message or "the request is not valid", details),
        )

    @app.exception_handler(HTTPException)
    async def handle_http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_body(
                exc.code if isinstance(exc, CodedHTTPError) else _status_code_name(exc.status_code), str(exc.detail)
            ),
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            content=_body(AgentMemError.code, "the server failed to handle this request"),
        )
