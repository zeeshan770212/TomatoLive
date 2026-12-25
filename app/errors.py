"""One error envelope for every JSON endpoint (Document 06, Section 6)."""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException

logger = logging.getLogger(__name__)

_HTTP_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    503: "DEPENDENCY_UNAVAILABLE",
}


class AppError(Exception):
    """Base for expected failures. Subclasses fix the status and default code."""

    status = 500
    code = "INTERNAL_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.details = details
        self.headers = headers


class BadRequestError(AppError):
    status, code = 400, "BAD_REQUEST"


class UnauthorizedError(AppError):
    status, code = 401, "UNAUTHORIZED"


class ForbiddenError(AppError):
    status, code = 403, "FORBIDDEN"


class NotFoundError(AppError):
    status, code = 404, "NOT_FOUND"


class ConflictError(AppError):
    status, code = 409, "CONFLICT"


class PayloadTooLargeError(AppError):
    status, code = 413, "PAYLOAD_TOO_LARGE"


class InvalidInputError(AppError):
    status, code = 422, "VALIDATION_ERROR"


class RateLimitedError(AppError):
    status, code = 429, "RATE_LIMITED"


class DependencyUnavailableError(AppError):
    status, code = 503, "DEPENDENCY_UNAVAILABLE"


def error_response(
    request: Request,
    status: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    if request_id:
        error["request_id"] = request_id
        headers = {**(headers or {}), "X-Request-ID": request_id}
    return JSONResponse({"error": error}, status, headers)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        return error_response(request, exc.status, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Report where and why, but never echo the submitted value.
        fields = [
            {
                "field": ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path")),
                "issue": e["msg"],
            }
            for e in exc.errors()
        ]
        return error_response(
            request, 422, "VALIDATION_ERROR", "Request validation failed", {"fields": fields}
        )

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, "HTTP_ERROR")
        headers = dict(exc.headers) if exc.headers else None
        return error_response(request, exc.status_code, code, str(exc.detail), headers=headers)

    async def _dependency(request: Request, exc: Exception) -> JSONResponse:
        logger.error("dependency.unavailable", extra={"error_type": type(exc).__name__})
        return error_response(
            request, 503, "DEPENDENCY_UNAVAILABLE", "A required service is unavailable"
        )

    for exc_type in (OperationalError, PoolTimeoutError, RedisConnectionError, RedisTimeoutError):
        app.add_exception_handler(exc_type, _dependency)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "http.unhandled_error",
            exc_info=exc,
            extra={"failed_request_id": getattr(request.state, "request_id", None)},
        )
        return error_response(request, 500, "INTERNAL_ERROR", "An unexpected error occurred")
