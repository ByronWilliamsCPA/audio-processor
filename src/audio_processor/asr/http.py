"""One HTTP request to a speech-to-text vendor, with failures sorted for retry.

Every failure is raised as ``ASRRequestError``, which answers the two questions
the orchestrator has: may the request be sent again now, and may the vendor
already have billed it. Neither the error nor anything chained to it holds the
API key, the request headers or the vendor's response body.
"""

from __future__ import annotations

import json
import re
import ssl
import time
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from functools import partial
from typing import TYPE_CHECKING, Final, cast

import httpx

from audio_processor.core.exceptions import ErrorCode, TranscriptionError
from audio_processor.core.redaction import redact
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping
    from pathlib import Path
    from typing import BinaryIO

    from pydantic import SecretStr

    from audio_processor.asr.base import RequestParams

logger = get_logger(__name__)

CONNECT_TIMEOUT_SECONDS: Final = 30.0
WRITE_TIMEOUT_SECONDS: Final = 300.0
POOL_TIMEOUT_SECONDS: Final = 30.0
_LOGGED_DETAIL_CHARS: Final = 1000
_VENDOR_CODE_CHARS: Final = 60

_CONTENT_TYPES: Final[dict[str, str]] = {
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
}


class ASRRequestError(TranscriptionError):
    """A vendor request that did not produce a response to save.

    Args:
        message (str): Safe description, without credentials or response body.
        vendor (str): Vendor name, for example ``deepgram``.
        error_code (str): Value of ``ErrorCode`` for the job record.
        status_code (int | None): HTTP status, when the vendor answered.
        transient (bool): True when the request may be sent again now.
        may_have_billed (bool): True when the vendor may have done the work.
            A transient failure is never billable.
        retry_after_seconds (float | None): Wait the vendor asked for.
    """

    def __init__(
        self,
        message: str,
        *,
        vendor: str,
        error_code: str = ErrorCode.ASR_ERROR,
        status_code: int | None = None,
        transient: bool = False,
        may_have_billed: bool = True,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(
            message,
            service_name=vendor,
            status_code=status_code,
            error_code=error_code,
            transient=transient,
        )
        self.may_have_billed: bool = may_have_billed and not transient
        self.retry_after_seconds: float | None = retry_after_seconds
        self.vendor: str = vendor

    def __reduce__(self) -> str | tuple[object, ...]:
        """Describe how to rebuild the error when it is unpickled.

        ``vendor`` is keyword-only, which the default for exceptions cannot
        pass back to the constructor.

        Returns:
            str | tuple[object, ...]: Constructor, its argument and the state.
        """
        build = partial(type(self), vendor=self.vendor)
        return (build, (self.message,), self.__dict__)


@dataclass(frozen=True, slots=True)
class _Failure:
    """How a request failed, as the fields of an ``ASRRequestError``."""

    message: str
    error_code: ErrorCode = ErrorCode.ASR_ERROR
    status_code: int | None = None
    transient: bool = False
    may_have_billed: bool = True
    retry_after_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class VendorResponse:
    """A successful (2xx) vendor response.

    Attributes:
        body (bytes): Response body, unmodified.
        headers (Mapping[str, str]): Response headers, with lower-case names.
        received_at (datetime): When the body had arrived (UTC).
        elapsed_seconds (float): Duration of the request.
    """

    body: bytes
    headers: Mapping[str, str]
    received_at: datetime
    elapsed_seconds: float


class APIKeyAuth(httpx.Auth):
    """Add the API key to a request only while it is being sent.

    This keeps the plain key out of the local variables of our own code, which
    some traceback renderers print.

    Args:
        header (str): Header name, for example ``Authorization``.
        key (SecretStr): API key.
        scheme (str | None): Word before the key, for example ``Token``.
    """

    def __init__(
        self, header: str, key: SecretStr, *, scheme: str | None = None
    ) -> None:
        self._header: str = header
        self._key: SecretStr = key
        self._scheme: str | None = scheme

    def auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response, None]:
        """Set the key header on the outgoing request.

        Args:
            request (httpx.Request): Request about to be sent.

        Yields:
            httpx.Request: The same request with the header set.
        """
        prefix = f"{self._scheme} " if self._scheme else ""
        request.headers[self._header] = prefix + self._key.get_secret_value()
        yield request


def audio_content_type(path: Path) -> str:
    """Pick the media type of an audio file from its suffix.

    Args:
        path (Path): Audio file.

    Returns:
        str: For example ``audio/flac``; ``application/octet-stream`` if unknown.
    """
    return _CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")


def open_audio(path: Path, *, vendor: str) -> BinaryIO:
    """Open the file to upload.

    Args:
        path (Path): Audio file.
        vendor (str): Vendor name, used in the error.

    Returns:
        BinaryIO: Open file; the caller closes it.

    Raises:
        ASRRequestError: If the file cannot be opened. Nothing was sent.
    """
    try:
        return path.open("rb")
    except OSError as exc:
        msg = f"Could not open the prepared audio file ({type(exc).__name__})"
        raise ASRRequestError(
            msg,
            vendor=vendor,
            error_code=ErrorCode.INTERNAL_ERROR,
            may_have_billed=False,
        ) from None


def send_once(
    url: str,
    *,
    vendor: str,
    label: str,
    auth: httpx.Auth,
    api_key: SecretStr,
    client: httpx.Client | None,
    read_timeout_seconds: float,
    retry_statuses: frozenset[int],
    params: RequestParams | None = None,
    headers: Mapping[str, str] | None = None,
    content: BinaryIO | None = None,
    data: RequestParams | None = None,
    files: Mapping[str, tuple[str, BinaryIO, str]] | None = None,
) -> VendorResponse:
    """POST to a vendor exactly once and sort any failure for retry.

    Args:
        url (str): Endpoint without query parameters.
        vendor (str): Vendor name, for example ``deepgram``.
        label (str): Vendor name as written in messages.
        auth (httpx.Auth): Adds the API key.
        api_key (SecretStr): The key, only so it can be removed from log text.
        client (httpx.Client | None): Client to use; None opens one for this call.
        read_timeout_seconds (float): Longest wait for the vendor to answer.
        retry_statuses (frozenset[int]): Statuses this vendor never bills for.
        params (RequestParams | None): Query parameters.
        headers (Mapping[str, str] | None): Extra request headers.
        content (BinaryIO | None): Raw request body.
        data (RequestParams | None): Multipart form fields.
        files (Mapping[str, tuple[str, BinaryIO, str]] | None): Multipart files
            as field name to (file name, file, content type).

    Returns:
        VendorResponse: The 2xx response.

    Raises:
        ASRRequestError: For every other outcome.
    """
    # #CRITICAL: security: errors built below must not carry the httpx exception
    # or request, whose headers hold the API key, so they are raised outside the
    # except blocks and __context__ stays empty.
    # #VERIFY: tests/unit/test_asr_http.py renders each error with its locals
    # and searches for the key.
    try:
        opened = httpx.Client() if client is None else nullcontext(client)
    except (OSError, ValueError, ssl.SSLError) as exc:
        msg = f"Could not set up the HTTP client ({type(exc).__name__})"
        raise ASRRequestError(
            msg,
            vendor=vendor,
            error_code=ErrorCode.INTERNAL_ERROR,
            may_have_billed=False,
        ) from None

    # #ASSUME: timing: the read timeout outlasts the vendor's own processing
    # limit (10 minutes at Deepgram, then 504), so we rarely give up first.
    # #VERIFY: Settings.asr_timeout_seconds stays above 660.
    timeout = httpx.Timeout(
        connect=CONNECT_TIMEOUT_SECONDS,
        read=read_timeout_seconds,
        write=WRITE_TIMEOUT_SECONDS,
        pool=POOL_TIMEOUT_SECONDS,
    )
    answer: httpx.Response | None = None
    failure: _Failure | None = None
    started = time.monotonic()
    try:
        with opened as http:
            answer = http.post(
                url,
                params=params,
                headers=headers,
                content=content,
                data=data,
                files=files,
                auth=auth,
                timeout=timeout,
                follow_redirects=False,
            )
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        failure = _transport_failure(exc, label=label)
    elapsed = time.monotonic() - started

    if answer is not None and answer.is_success:
        return VendorResponse(
            body=answer.content,
            headers=dict(answer.headers),
            received_at=datetime.now(UTC),
            elapsed_seconds=elapsed,
        )
    if answer is not None:
        failure = _status_failure(
            answer,
            vendor=vendor,
            label=label,
            api_key=api_key,
            retry_statuses=retry_statuses,
        )
    failure = failure or _Failure(f"The request to {label} got no response")
    logger.warning(
        "asr_request_failed",
        provider=vendor,
        error=failure.message,
        may_have_billed=failure.may_have_billed and not failure.transient,
    )
    raise ASRRequestError(
        failure.message,
        vendor=vendor,
        error_code=failure.error_code,
        status_code=failure.status_code,
        transient=failure.transient,
        may_have_billed=failure.may_have_billed,
        retry_after_seconds=failure.retry_after_seconds,
    )


def parse_retry_after(value: str | None, *, now: datetime) -> float | None:
    """Read a ``Retry-After`` header.

    Args:
        value (str | None): Header value: a number of seconds or an HTTP date.
        now (datetime): Current time (UTC), used with a date.

    Returns:
        float | None: Seconds to wait, or None when absent or unreadable.
    """
    text = (value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"[0-9]+(\.[0-9]+)?", text):
        return float(text)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())


def _transport_failure(exc: Exception, *, label: str) -> _Failure:
    """Sort a failure that left no HTTP status.

    Args:
        exc (Exception): What httpx raised.
        label (str): Vendor name as written in messages.

    Returns:
        _Failure: Description without any reference to ``exc``.
    """
    kind = type(exc).__name__
    timed_out = isinstance(exc, httpx.TimeoutException)
    # Raised before a connection exists, so the vendor received nothing.
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        return _Failure(
            f"Could not connect to {label} ({kind})",
            error_code=ErrorCode.ASR_TIMEOUT if timed_out else ErrorCode.ASR_ERROR,
            transient=True,
        )
    never_sent = (
        httpx.PoolTimeout,
        httpx.ProxyError,
        httpx.UnsupportedProtocol,
        httpx.InvalidURL,
    )
    if isinstance(exc, never_sent):
        return _Failure(
            f"The request to {label} could not be sent ({kind})",
            may_have_billed=False,
        )
    # #CRITICAL: payment: from here on the upload may have reached the vendor,
    # which may finish and bill it after we stop listening.
    # #VERIFY: none of these is marked transient.
    outcome = "timed out" if timed_out else "failed"
    return _Failure(
        f"The request to {label} {outcome} after it may have been received ({kind})",
        error_code=ErrorCode.ASR_TIMEOUT if timed_out else ErrorCode.ASR_ERROR,
    )


def _status_failure(
    response: httpx.Response,
    *,
    vendor: str,
    label: str,
    api_key: SecretStr,
    retry_statuses: frozenset[int],
) -> _Failure:
    """Sort a non-2xx response.

    Args:
        response (httpx.Response): The vendor's answer.
        vendor (str): Vendor name.
        label (str): Vendor name as written in messages.
        api_key (SecretStr): Removed from any text that is logged or returned.
        retry_statuses (frozenset[int]): Statuses this vendor never bills for.

    Returns:
        _Failure: Names the status and the vendor's short code.
    """
    status = response.status_code
    code, detail = _describe_error_body(response.content)
    code = redact(code, api_key)
    logger.warning(
        "asr_request_rejected",
        provider=vendor,
        status_code=status,
        vendor_code=code,
        detail=redact(detail, api_key, limit=_LOGGED_DETAIL_CHARS),
    )
    if status in {401, 403}:
        error_code = ErrorCode.ASR_AUTH_ERROR
    elif status == 504:
        error_code = ErrorCode.ASR_TIMEOUT
    else:
        error_code = ErrorCode.ASR_ERROR
    suffix = f" ({code})" if code else ""
    return _Failure(
        f"{label} returned HTTP {status}{suffix}",
        error_code=error_code,
        status_code=status,
        transient=status in retry_statuses,
        # A 3xx or 4xx is a refusal. A 5xx can follow finished work.
        may_have_billed=status >= 500,
        retry_after_seconds=parse_retry_after(
            cast("str | None", response.headers.get("retry-after")),
            now=datetime.now(UTC),
        ),
    )


def _describe_error_body(body: bytes) -> tuple[str, str]:
    """Pull the vendor's short error code out of an error response.

    Deepgram sends ``{"err_code": ..., "err_msg": ...}``. ElevenLabs sends
    ``{"detail": {"status": ..., "message": ...}}``.

    Args:
        body (bytes): Error response body.

    Returns:
        tuple[str, str]: Short code (possibly empty) and text for the log.
    """
    text = body[: _LOGGED_DETAIL_CHARS * 4].decode("utf-8", errors="replace")
    try:
        payload = cast("object", json.loads(body))
    except (ValueError, RecursionError):
        return "", text
    if not isinstance(payload, dict):
        return "", text
    fields = cast("dict[str, object]", payload)
    nested = fields.get("detail")
    if isinstance(nested, dict):
        fields = cast("dict[str, object]", nested)
    for name in ("err_code", "error_code", "code", "status", "category"):
        value = fields.get(name)
        if isinstance(value, str) and value:
            safe = re.sub(r"[^A-Za-z0-9 _.-]", "", value)
            return safe[:_VENDOR_CODE_CHARS], text
    return "", text
