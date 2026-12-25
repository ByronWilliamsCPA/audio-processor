"""Refuse an upload for a bad key or excess size before reading all of it.

FastAPI reads the whole multipart body before a route or its dependencies run,
so those checks have to sit in front of it, as ASGI middleware.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from fastapi import HTTPException, status
from starlette.datastructures import Headers

from audio_processor.api.errors import CodedHTTPError, http_error_response
from audio_processor.api.security import API_KEY_HEADER, check_api_key
from audio_processor.core.config import settings
from audio_processor.core.exceptions import ErrorCode

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Room for the multipart boundaries and the form fields beside the file.
MULTIPART_OVERHEAD_BYTES: Final = 256 * 1024


def _too_large() -> CodedHTTPError:
    """Build the error of an upload over the size limit.

    Returns:
        CodedHTTPError: 413 with ``FILE_TOO_LARGE``.
    """
    return CodedHTTPError(
        status.HTTP_413_CONTENT_TOO_LARGE,
        f"File too large. Maximum size is {settings.audio_max_file_size_mb} MB",
        ErrorCode.FILE_TOO_LARGE,
    )


class UploadGuardMiddleware:
    """Check the key and the size of uploads as they arrive.

    Args:
        app (ASGIApp): The application behind the check.
        path (str): Route that accepts uploads.
    """

    def __init__(self, app: ASGIApp, path: str) -> None:
        self.app: ASGIApp = app
        self.path: str = path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check an upload request and pass everything else through.

        Args:
            scope (Scope): ASGI connection scope.
            receive (Receive): Reads the request body.
            send (Send): Writes the response.
        """
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        root_path = str(scope.get("root_path", ""))
        if str(scope["path"]).removeprefix(root_path) != self.path:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        limit = settings.max_file_size_bytes + MULTIPART_OVERHEAD_BYTES
        try:
            # #CRITICAL: security: nothing of the body has been read yet.
            # #VERIFY: tests/integration/test_upload_guard.py gets 401 and 413
            # from a real server while the body is still unsent.
            check_api_key(headers.get(API_KEY_HEADER))
            declared = headers.get("content-length", "")
            if declared.isdigit() and int(declared) > limit:
                raise _too_large()
        except HTTPException as exc:
            await http_error_response(exc)(scope, receive, send)
            return

        read = 0

        async def counted() -> Message:
            nonlocal read
            message = await receive()
            if message["type"] == "http.request":
                read += len(message.get("body", b""))
                # A declared length can be absent or untrue. FastAPI passes an
                # HTTPException raised while it reads the body to its handler.
                if read > limit:
                    raise _too_large()
            return message

        await self.app(scope, counted, send)
