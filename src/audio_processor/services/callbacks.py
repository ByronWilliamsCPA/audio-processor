"""Tell the sender of a job how it is going (ADR-012).

The bodies are those of the Ingest to Prepare-Audio contract, section 4.2. A
callback is a notification and never part of the job: it is queued here and
sent on its own time, and nothing that goes wrong with it reaches the job.
Delivery is best effort and held in memory, so ``GET /api/v1/status`` stays the
record of a job.

``callback_url`` is chosen by whoever submits a job. It may therefore name only
a host the operator listed, redirects are not followed, no proxy from the
environment is used, and nothing of the URL beyond its host, and never the
shared secret, is written to a log.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

import httpx

from audio_processor.core.config import settings
from audio_processor.core.exceptions import ErrorCode, ValidationError
from audio_processor.core.models import JobStatus
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = get_logger(__name__)

# The name of the header, not the secret.
SECRET_HEADER: Final = "X-Callback-Secret"  # noqa: S105
CALLBACKS_DISABLED: Final = "CALLBACKS_DISABLED"
URL_NOT_ALLOWED: Final = "CALLBACK_URL_NOT_ALLOWED"
# How long a process that is stopping waits for callbacks still to be sent.
DRAIN_SECONDS: Final = 15.0

_MAX_URL_CHARS: Final = 2048
_DEFAULT_PORTS: Final[Mapping[str, int]] = MappingProxyType({"https": 443, "http": 80})
# Requests in flight, and callbacks waiting, in one process.
_MAX_REQUESTS: Final = 8
_MAX_PENDING: Final = 1000
_MAX_BACKOFF_SECONDS: Final = 30.0
# Statuses that say the same request may succeed later.
_RETRY_STATUSES: Final = frozenset({408, 425, 429})

# The contract's name for each of our states. It also has "validating", which
# we never send: the upload is validated while the request is still open.
_STATES: Final[Mapping[JobStatus, str]] = MappingProxyType(
    {
        JobStatus.PENDING: "queued",
        JobStatus.QUEUED: "queued",
        JobStatus.PREPROCESSING: "conditioning",
        JobStatus.TRANSCRIBING: "transcribing",
        JobStatus.POSTPROCESSING: "assembling",
        JobStatus.COMPLETED: "completed",
        JobStatus.FAILED: "failed",
    }
)
# Codes the contract shares with us.
_SHARED_CODES: Final = frozenset(
    {
        ErrorCode.INVALID_FILE_TYPE,
        ErrorCode.FILE_TOO_LARGE,
        ErrorCode.FILE_TOO_SHORT,
        ErrorCode.QUALITY_TOO_LOW,
        ErrorCode.INTERNAL_ERROR,
    }
)
_VENDOR_CODES: Final = frozenset(
    {ErrorCode.ASR_ERROR, ErrorCode.ASR_AUTH_ERROR, ErrorCode.TRANSCRIPT_PARSE_ERROR}
)


class CallbackRefusedError(ValidationError):
    """A ``callback_url`` this service will not send to.

    Args:
        message (str): Why, without quoting the URL.
        error_code (str): ``CALLBACKS_DISABLED`` or
            ``CALLBACK_URL_NOT_ALLOWED``.
    """

    def __init__(self, message: str, *, error_code: str = URL_NOT_ALLOWED) -> None:
        super().__init__(message, field="callback_url", error_code=error_code)


def check_callback_url(url: str) -> httpx.URL:
    """Refuse a URL that is not one the operator allowed.

    It is checked when a job is submitted and again when something is sent,
    because the allowed hosts may have changed in between.

    Args:
        url (str): The URL as submitted.

    Returns:
        httpx.URL: The parsed URL; it is the one to send to, so that what was
        checked and what is used cannot differ.

    Raises:
        CallbackRefusedError: If callbacks are off or the URL is not allowed.
    """
    allowed = settings.callback_host_set
    if not allowed:
        msg = "Callbacks are off on this service, so callback_url cannot be used"
        raise CallbackRefusedError(msg, error_code=CALLBACKS_DISABLED)
    # #CRITICAL: security: the service posts to this address from inside the
    # network, so anything not plainly on the operator's list is refused
    # (server-side request forgery).
    # #VERIFY: tests/unit/test_callback_rules.py.
    if len(url) > _MAX_URL_CHARS or any(c <= " " or c in "\\\x7f" for c in url):
        msg = "callback_url is too long or holds characters a URL cannot"
        raise CallbackRefusedError(msg)
    try:
        target = httpx.URL(url)
        host = target.raw_host.decode("ascii").lower()
    except (httpx.InvalidURL, ValueError):
        msg = "callback_url is not a URL"
        raise CallbackRefusedError(msg) from None
    schemes = ("https", "http") if settings.callback_allow_http else ("https",)
    if target.scheme not in schemes:
        msg = f"callback_url must use {' or '.join(schemes)}"
        raise CallbackRefusedError(msg)
    if target.userinfo:
        msg = "callback_url must not hold a user name or password"
        raise CallbackRefusedError(msg)
    # target.port is None for the default port of the scheme.
    port = target.port or _DEFAULT_PORTS[target.scheme]
    if not any(
        host == name and (target.port is None if wanted is None else port == wanted)
        for name, wanted in allowed
    ):
        msg = "callback_url names a host or port that is not allowed"
        raise CallbackRefusedError(msg)
    return target


def contract_error_code(code: str, provider: str) -> str:
    """Name a failure the way the contract does.

    Args:
        code (str): Value of ``ErrorCode``.
        provider (str): Vendor the job used.

    Returns:
        str: The contract's code. It names only Deepgram, so a failure of
        another vendor keeps our ``ASR_ERROR`` or ``ASR_TIMEOUT``.
    """
    if code in _SHARED_CODES:
        return code
    if code == ErrorCode.NO_SPEECH:
        return ErrorCode.QUALITY_TOO_LOW
    deepgram = provider == "deepgram"
    if code in _VENDOR_CODES:
        return "DEEPGRAM_ERROR" if deepgram else ErrorCode.ASR_ERROR
    if code == ErrorCode.ASR_TIMEOUT:
        return "DEEPGRAM_TIMEOUT" if deepgram else ErrorCode.ASR_TIMEOUT
    return ErrorCode.INTERNAL_ERROR


def callback_body(
    job_id: str,
    job_input: Mapping[str, object],
    status: JobStatus,
    *,
    percent: int,
    error_code: str | None = None,
    message: str | None = None,
) -> dict[str, object]:
    """Describe a state change in the contract's words.

    Args:
        job_id (str): Job identifier.
        job_input (Mapping[str, object]): The record's ``input``.
        status (JobStatus): State the job has entered.
        percent (int): Share done.
        error_code (str | None): Why it failed, as ``ErrorCode``.
        message (str | None): The failure, safe to send.

    Returns:
        dict[str, object]: The JSON body.
    """
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    error: dict[str, object] | None = None
    if error_code is not None:
        provider = str(job_input.get("provider") or settings.asr_provider)
        error = {
            "code": contract_error_code(error_code, provider),
            "message": message or "",
            # Ours is exact: OUTCOME_UNKNOWN, say, means do not resubmit blindly.
            "details": {"service_code": error_code},
        }
    body: dict[str, object] = {
        "trace_id": job_input.get("trace_id") or job_id,
        "document_id": job_input.get("document_id") or job_id,
        "state": _STATES[status],
        "timestamp": now.replace("+00:00", "Z"),
        "progress_pct": percent,
        "error": error,
    }
    if status is JobStatus.COMPLETED:
        body["output_uri"] = (
            f"{settings.public_base_url}/api/v1/artifacts/{job_id}"
            "/TranscriptMetadata.json"
        )
    return body


class CallbackSender:
    """Send callbacks in the background of one event loop.

    The callbacks of a job are sent one after another, so a receiver sees them
    in the order they happened; different jobs do not wait for each other,
    beyond a shared limit on requests in flight.

    Args:
        backoff_seconds (float): Wait before the second attempt; it doubles
            after each further one.
    """

    def __init__(self, *, backoff_seconds: float = 1.0) -> None:
        self._backoff: float = backoff_seconds
        self._pending: set[asyncio.Task[None]] = set()
        self._latest: dict[str, asyncio.Task[None]] = {}
        self._slots: asyncio.Semaphore = asyncio.Semaphore(_MAX_REQUESTS)
        self._client: httpx.AsyncClient | None = None

    def notify(
        self,
        job_id: str,
        job_input: Mapping[str, object],
        status: JobStatus,
        *,
        percent: int,
        error_code: str | None = None,
        message: str | None = None,
    ) -> None:
        """Queue the callback of a state change and return at once.

        Does nothing for a job without a ``callback_url``. Never raises.

        Args:
            job_id (str): Job identifier.
            job_input (Mapping[str, object]): The record's ``input``.
            status (JobStatus): State the job has entered.
            percent (int): Share done.
            error_code (str | None): Why it failed, as ``ErrorCode``.
            message (str | None): The failure, safe to send.
        """
        url = job_input.get("callback_url")
        if not isinstance(url, str) or not url:
            return
        try:
            body = callback_body(
                job_id,
                job_input,
                status,
                percent=percent,
                error_code=error_code,
                message=message,
            )
            content = json.dumps(body).encode()
            if len(self._pending) >= _MAX_PENDING:
                logger.warning("callback_dropped", job_id=job_id, reason="backlog")
                return
            task = asyncio.get_running_loop().create_task(
                self._deliver(
                    self._latest.get(job_id), job_id, str(body["state"]), url, content
                )
            )
        # #CRITICAL: data-integrity: the job's outcome is already recorded, and
        # nothing about telling someone may change it.
        # #VERIFY: tests/integration/test_callback_delivery.py queues a broken
        # record.
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "callback_not_queued", job_id=job_id, error_type=type(exc).__name__
            )
            return
        self._pending.add(task)
        self._latest[job_id] = task
        task.add_done_callback(partial(self._forget, job_id))

    async def drain(self, timeout_seconds: float = DRAIN_SECONDS) -> None:
        """Wait for queued callbacks, give up on the rest and disconnect.

        Args:
            timeout_seconds (float): Longest wait.
        """
        if self._pending:
            _, waiting = await asyncio.wait(set(self._pending), timeout=timeout_seconds)
            if waiting:
                for task in waiting:
                    _ = task.cancel()
                _ = await asyncio.wait(waiting)
                logger.warning("callbacks_abandoned", count=len(waiting))
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _forget(self, job_id: str, task: asyncio.Task[None]) -> None:
        """Drop a finished delivery.

        Args:
            job_id (str): Job identifier.
            task (asyncio.Task[None]): The delivery.
        """
        self._pending.discard(task)
        if self._latest.get(job_id) is task:
            del self._latest[job_id]

    async def _deliver(
        self,
        previous: asyncio.Task[None] | None,
        job_id: str,
        state: str,
        url: str,
        content: bytes,
    ) -> None:
        """Send one callback, trying again while that can help.

        Args:
            previous (asyncio.Task[None] | None): The job's earlier delivery.
            job_id (str): Job identifier.
            state (str): State being reported, for the log.
            url (str): Where to send it.
            content (bytes): The JSON body.
        """
        if previous is not None:
            _ = await asyncio.wait([previous])
        try:
            target = check_callback_url(url)
            outcome, again = await self._post(target, content)
            attempt = 1
            while outcome and again and attempt < settings.callback_max_attempts:
                wait = self._backoff * (1 << (attempt - 1))
                await asyncio.sleep(min(wait, _MAX_BACKOFF_SECONDS))
                outcome, again = await self._post(target, content)
                attempt += 1
            if outcome is None:
                logger.info("callback_sent", job_id=job_id, state=state)
                return
            # The host only: the path and query can hold tokens.
            logger.warning(
                "callback_failed",
                job_id=job_id,
                state=state,
                host=target.host,
                attempts=attempt,
                outcome=outcome,
            )
        except CallbackRefusedError as exc:
            logger.warning(
                "callback_dropped", job_id=job_id, state=state, reason=exc.error_code
            )
        # #CRITICAL: security: an unexpected error's message can quote the URL,
        # and one left in a task is printed by asyncio.
        # #VERIFY: tests/integration/test_callback_delivery.py searches the log.
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "callback_failed",
                job_id=job_id,
                state=state,
                error_type=type(exc).__name__,
            )

    async def _post(self, target: httpx.URL, content: bytes) -> tuple[str | None, bool]:
        """Make one request.

        Args:
            target (httpx.URL): Checked URL.
            content (bytes): The JSON body.

        Returns:
            tuple[str | None, bool]: None when it was accepted, else what went
            wrong, and whether another attempt may help.
        """
        secret = settings.callback_secret
        headers = {"Content-Type": "application/json"}
        if secret is not None:
            headers[SECRET_HEADER] = secret.get_secret_value()
        limit = settings.callback_timeout_seconds
        if self._client is None:
            # #CRITICAL: security: never through a proxy named in the
            # environment. A proxy looks the allowed host up for itself and,
            # over http, is handed the secret and the URL, and its answer is
            # taken for the receiver's. With a transport of its own httpx
            # ignores those variables and still reads SSL_CERT_FILE, so a
            # private certificate authority keeps working.
            # #VERIFY: tests/integration/test_callback_delivery.py sets a proxy
            # and sends over https to a certificate of its own.
            self._client = httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(), timeout=limit
            )
        async with self._slots:
            try:
                # #EDGE: timing: httpx limits each read and write, so a receiver
                # that trickles its answer is also held to one total.
                # #VERIFY: tests/integration/test_callback_delivery.py does both.
                async with asyncio.timeout(limit):
                    request = self._client.build_request(
                        "POST",
                        target,
                        content=content,
                        headers=headers,
                        timeout=limit,
                    )
                    # Only the status is read: the body may be of any size.
                    response = await self._client.send(
                        request, stream=True, follow_redirects=False
                    )
                    await response.aclose()
                    status = response.status_code
            except (TimeoutError, httpx.TransportError) as exc:
                return type(exc).__name__, True
        if 200 <= status < 300:
            return None, False
        again = status in _RETRY_STATUSES or status >= 500
        return f"status {status}", again
