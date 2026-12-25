"""Turn an exception into what a client may be told.

Every failure of a job, and every rejected upload, is reported with a code from
``ErrorCode`` and a message that holds no server path and no credential.
"""

from __future__ import annotations

import re
from typing import Final

from audio_processor.core.config import settings
from audio_processor.core.exceptions import (
    ErrorCode,
    JobTimeoutError,
    ProjectBaseError,
)
from audio_processor.core.redaction import configured_secrets, redact

_MAX_MESSAGE_CHARS: Final = 500
# Two or more path segments that do not follow a URL scheme or host.
_ABSOLUTE_PATH: Final = re.compile(r"(?<![\w./:-])(?:/[^\s'\"/:,;()\[\]]+){2,}/?")

UNEXPECTED_ERROR_MESSAGE: Final = "An unexpected error occurred"


def error_code_of(error: BaseException) -> ErrorCode:
    """Find the agreed code of an exception.

    Args:
        error (BaseException): What was raised.

    Returns:
        ErrorCode: Its code when it carries one, else ``INTERNAL_ERROR``.
    """
    code = error.error_code if isinstance(error, ProjectBaseError) else None
    return ErrorCode(code) if code in set(ErrorCode) else ErrorCode.INTERNAL_ERROR


def public_message(message: str) -> str:
    """Make a message safe to store and return to a client.

    Args:
        message (str): Message of one of this project's exceptions.

    Returns:
        str: The message without server paths or credentials.
    """
    # #CRITICAL: security: job records and API bodies are read by clients.
    # #VERIFY: tests/unit/test_failures.py.
    without_paths = _ABSOLUTE_PATH.sub("[path]", message)
    return redact(
        without_paths, *configured_secrets(settings), limit=_MAX_MESSAGE_CHARS
    )


def describe_failure(error: BaseException, *, stage: str) -> tuple[ErrorCode, str]:
    """Describe why a job failed.

    A message is kept only for this project's own exceptions, whose messages
    are written for clients. Anything else is reported as unexpected.

    Args:
        error (BaseException): What stopped the job.
        stage (str): Pipeline stage that was running.

    Returns:
        tuple[ErrorCode, str]: The code and a safe message.
    """
    if isinstance(error, JobTimeoutError):
        # Time spent waiting for the vendor has its own code.
        code = (
            ErrorCode.ASR_TIMEOUT
            if stage == "transcribing"
            else ErrorCode.INTERNAL_ERROR
        )
        msg = f"{error.message} (stage: {stage})"
        return code, public_message(msg)
    if isinstance(error, ProjectBaseError):
        return error_code_of(error), public_message(error.message)
    return ErrorCode.INTERNAL_ERROR, UNEXPECTED_ERROR_MESSAGE
