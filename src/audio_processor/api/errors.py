"""Error bodies of the API.

Every failed request is answered with ``{"detail": ..., "error_code": ...}``.
Failures of audio processing use the agreed ``ErrorCode`` values, which job
records carry too. Requests refused before any job is involved (a bad key, an
unknown id, a bad option) use ``RequestErrorCode``.

No body holds a server path or a credential.
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, cast

from fastapi import HTTPException, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from audio_processor.core.exceptions import (
    ERROR_HTTP_STATUS,
    AuthenticationError,
    AuthorizationError,
    BusinessLogicError,
    ErrorCode,
    ExternalServiceError,
    ProjectBaseError,
    ResourceNotFoundError,
    ValidationError,
)
from audio_processor.core.failures import UNEXPECTED_ERROR_MESSAGE, public_message
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fastapi import FastAPI, Request

logger = get_logger(__name__)


class RequestErrorCode(StrEnum):
    """Codes of requests refused before any audio is processed."""

    INVALID_REQUEST = "INVALID_REQUEST"
    UNAUTHORIZED = "UNAUTHORIZED"
    NOT_FOUND = "NOT_FOUND"
    NOT_COMPLETED = "NOT_COMPLETED"
    RATE_LIMITED = "RATE_LIMITED"
    CALLBACKS_DISABLED = "CALLBACKS_DISABLED"
    CALLBACK_URL_NOT_ALLOWED = "CALLBACK_URL_NOT_ALLOWED"


class CodedHTTPError(HTTPException):
    """An HTTP error that names its code.

    Args:
        status_code (int): HTTP status.
        detail (str): What is wrong, without paths or credentials.
        error_code (str): Value of ``ErrorCode`` or ``RequestErrorCode``.
        headers (dict[str, str] | None): Extra response headers.
    """

    def __init__(
        self,
        status_code: int,
        detail: str,
        error_code: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.error_code: str = error_code


_STATUS_CODES: Final[Mapping[int, str]] = MappingProxyType(
    {
        status.HTTP_401_UNAUTHORIZED: RequestErrorCode.UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND: RequestErrorCode.NOT_FOUND,
        status.HTTP_413_CONTENT_TOO_LARGE: ErrorCode.FILE_TOO_LARGE,
        status.HTTP_429_TOO_MANY_REQUESTS: RequestErrorCode.RATE_LIMITED,
    }
)

# Statuses of exceptions whose code is not one of the agreed list.
_CLASS_STATUSES: Final[tuple[tuple[type[ProjectBaseError], int], ...]] = (
    (ValidationError, status.HTTP_422_UNPROCESSABLE_CONTENT),
    (ResourceNotFoundError, status.HTTP_404_NOT_FOUND),
    (AuthenticationError, status.HTTP_401_UNAUTHORIZED),
    (AuthorizationError, status.HTTP_403_FORBIDDEN),
    (ExternalServiceError, status.HTTP_502_BAD_GATEWAY),
    (BusinessLogicError, status.HTTP_409_CONFLICT),
)


def error_response(
    status_code: int,
    detail: object,
    error_code: str,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Build the body of a failed request.

    Args:
        status_code (int): HTTP status.
        detail (object): Message, or the list of invalid fields.
        error_code (str): Machine-readable code.
        headers (Mapping[str, str] | None): Extra response headers.

    Returns:
        JSONResponse: The response.
    """
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail, "error_code": str(error_code)},
        headers=dict(headers) if headers else None,
    )


def http_error_response(error: StarletteHTTPException) -> JSONResponse:
    """Answer an HTTP error.

    Args:
        error (StarletteHTTPException): The error.

    Returns:
        JSONResponse: Its status and message with a code.
    """
    code = error.error_code if isinstance(error, CodedHTTPError) else None
    if code is None:
        fallback = (
            ErrorCode.INTERNAL_ERROR
            if error.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR
            else RequestErrorCode.INVALID_REQUEST
        )
        code = _STATUS_CODES.get(error.status_code, fallback)
    return error_response(error.status_code, error.detail, code, error.headers)


def project_error_response(error: ProjectBaseError) -> JSONResponse:
    """Answer one of this project's exceptions.

    Args:
        error (ProjectBaseError): The exception.

    Returns:
        JSONResponse: Status, safe message and code.
    """
    message = public_message(error.message)
    if error.error_code in set(ErrorCode):
        code = ErrorCode(error.error_code)
        return error_response(ERROR_HTTP_STATUS[code], message, code)
    for kind, status_code in _CLASS_STATUSES:
        if isinstance(error, kind):
            fallback = (
                ErrorCode.ASR_ERROR
                if kind is ExternalServiceError
                else RequestErrorCode.INVALID_REQUEST
            )
            return error_response(status_code, message, fallback)
    return error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR, message, ErrorCode.INTERNAL_ERROR
    )


async def _handle_http_error(request: Request, exc: Exception) -> JSONResponse:
    """Handle an HTTP error raised anywhere.

    Args:
        request (Request): The request.
        exc (Exception): The error.

    Returns:
        JSONResponse: The response.
    """
    _ = request
    # Starlette only hands a handler the class it was registered for.
    return http_error_response(cast("StarletteHTTPException", exc))


async def _handle_project_error(request: Request, exc: Exception) -> JSONResponse:
    """Handle one of this project's exceptions.

    Args:
        request (Request): The request.
        exc (Exception): The exception.

    Returns:
        JSONResponse: The response.
    """
    error = cast("ProjectBaseError", exc)
    logger.warning(
        "request_failed",
        path=request.url.path,
        error_type=type(error).__name__,
        error_code=error.error_code,
    )
    return project_error_response(error)


async def _handle_invalid_request(request: Request, exc: Exception) -> JSONResponse:
    """Handle a request that does not match the endpoint's parameters.

    Args:
        request (Request): The request.
        exc (Exception): The validation failure.

    Returns:
        JSONResponse: The invalid fields, without the values that were sent.
    """
    _ = request
    problems = [
        {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
        for error in cast("RequestValidationError", exc).errors()
    ]
    return error_response(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        problems,
        RequestErrorCode.INVALID_REQUEST,
    )


async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    """Handle an exception nothing else did.

    Args:
        request (Request): The request.
        exc (Exception): The exception.

    Returns:
        JSONResponse: A message that says nothing about the server.
    """
    # Called outside an `except` block, so the exception is passed explicitly.
    logger.error(
        "unhandled_exception",
        exc_info=exc,
        exc_type=type(exc).__name__,
        path=request.url.path,
        method=request.method,
    )
    return error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        UNEXPECTED_ERROR_MESSAGE,
        ErrorCode.INTERNAL_ERROR,
    )


def register_error_handlers(app: FastAPI) -> None:
    """Give every failure of an application the same body.

    Args:
        app (FastAPI): The application.
    """
    app.add_exception_handler(StarletteHTTPException, _handle_http_error)
    app.add_exception_handler(ProjectBaseError, _handle_project_error)
    app.add_exception_handler(RequestValidationError, _handle_invalid_request)
    app.add_exception_handler(Exception, _handle_unexpected)
