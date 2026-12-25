"""API routes for audio processing.

This module defines the REST API endpoints for:
- POST /api/v1/process - Submit audio for processing
- GET /api/v1/status/{job_id} - Check job status
- GET /api/v1/results/{job_id} - Get job results
- GET /api/v1/artifacts/{job_id}/{artifact_name} - Download artifacts
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Any, Final, cast

import anyio
import anyio.to_thread
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse

from audio_processor.api.errors import CodedHTTPError, RequestErrorCode
from audio_processor.api.models import (
    ErrorResponse,
    JobResultsResponse,
    ProcessingTimes,
)
from audio_processor.api.security import rate_limit, require_api_key
from audio_processor.asr.base import LANGUAGE_PATTERN
from audio_processor.asr.factory import PROVIDER_NAMES
from audio_processor.asr.keyterms import parse_keyterms
from audio_processor.core.artifact_store import ARTIFACT_CONTENT_TYPES, ArtifactStore
from audio_processor.core.config import settings
from audio_processor.core.exceptions import ErrorCode, ProjectBaseError
from audio_processor.core.job_files import upload_path
from audio_processor.core.job_store import InMemoryJobStore, JobStore
from audio_processor.core.models import (
    NON_TERMINAL_STATUSES,
    AudioJobInput,
    AudioJobProgress,
    JobResult,
    JobStatus,
    JobStatusResponse,
    ProcessAudioResponse,
)
from audio_processor.jobs.lost_jobs import fail_if_lost
from audio_processor.jobs.queue import enqueue_task
from audio_processor.services.audio_converter import (
    SUPPORTED_SUFFIXES,
    AudioConverter,
)
from audio_processor.services.callbacks import (
    CallbackRefusedError,
    CallbackSender,
    check_callback_url,
)
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping

    from arq import ArqRedis

    from audio_processor.core.job_store import JobRecord

logger = get_logger(__name__)

# Create router with prefix. API-key authentication is enforced on every
# /api/v1 route (a no-op unless auth_required is enabled).
router = APIRouter(
    prefix="/api/v1",
    tags=["Audio Processing"],
    dependencies=[Depends(require_api_key)],
)

# Process-local fallback store. In production, a RedisJobStore is attached to
# ``app.state.job_store`` at startup (see api/__init__.py) so the API and the
# ARQ worker share job state. The in-memory store is used for development and
# tests, and is the single source of truth when no store is attached.
_default_store = InMemoryJobStore()

# The key of each output file in the results body.
ARTIFACT_KEYS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "docling_dom.json": "docling_dom",
        "transcript.txt": "transcript_txt",
        "transcript_simple.txt": "transcript_simple",
        "transcript.srt": "transcript_srt",
        "transcript.vtt": "transcript_vtt",
        "transcript.html": "transcript_html",
        "review.json": "review",
        "TranscriptMetadata.json": "transcript_metadata",
    }
)


def _error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """Describe the failures of a route for the API document.

    Args:
        *status_codes (int): HTTP statuses the route can answer with.

    Returns:
        dict[int | str, dict[str, Any]]: The ``responses`` argument of a route.
    """
    return {code: {"model": ErrorResponse} for code in status_codes}


def _get_job_store() -> InMemoryJobStore:  # pyright: ignore[reportUnusedFunction]
    """Return the process-local in-memory job store.

    Exposed as a test seam for direct record injection/inspection; not called
    within this module (request handlers use :func:`get_job_store`).

    Returns:
        InMemoryJobStore: The module-level in-memory job store.
    """
    return _default_store


def get_job_store(request: Request) -> JobStore:
    """Resolve the job store for a request.

    Prefers a store attached to ``app.state`` (e.g. a Redis-backed store wired
    at startup); otherwise falls back to the process-local in-memory store.

    Args:
        request (Request): The incoming request.

    Returns:
        JobStore: The active job store.
    """
    store = getattr(request.app.state, "job_store", None)
    if isinstance(store, JobStore):
        return store
    return _default_store


def _callbacks(request: Request) -> CallbackSender:
    """Find the sender of callbacks, making one if startup did not.

    Args:
        request (Request): The incoming request.

    Returns:
        CallbackSender: The application's sender.
    """
    sender = getattr(request.app.state, "callbacks", None)
    if not isinstance(sender, CallbackSender):
        sender = CallbackSender()
        request.app.state.callbacks = sender
    return sender


def _arq_pool(request: Request) -> ArqRedis | None:
    """Find the queue connection opened at startup.

    Args:
        request (Request): The incoming request.

    Returns:
        ArqRedis | None: The connection, or None without a queue.
    """
    return cast("ArqRedis | None", getattr(request.app.state, "arq_pool", None))


def _parse_iso(value: object) -> datetime | None:
    """Best-effort parse of a stored timestamp.

    Args:
        value (object): A datetime, an ISO-8601 string, or anything else.

    Returns:
        datetime | None: The parsed datetime, or ``None`` if absent/unparseable.
    """
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


async def _maybe_enqueue(request: Request, job_id: str) -> None:
    """Enqueue a job to the ARQ worker when enqueueing is enabled.

    No-op when ``enqueue_enabled`` is false, leaving the job queued in the
    store. Only the id is sent; the worker reads the input from the record.

    Args:
        request (Request): The incoming request (source of the ARQ pool on app state).
        job_id (str): Unique job identifier, also used as the queue's id.

    Raises:
        CodedHTTPError: If enqueueing is enabled but no ARQ pool is configured.
    """
    if not settings.enqueue_enabled:
        return
    pool = _arq_pool(request)
    if pool is None:
        # Enqueueing is enabled but no pool is configured: the job would be
        # stranded QUEUED forever. Fail loudly rather than silently accept it.
        logger.error("enqueue_pool_missing", job_id=job_id)
        raise CodedHTTPError(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Job enqueueing is enabled but no worker pool is configured",
            ErrorCode.INTERNAL_ERROR,
        )
    # #CRITICAL: concurrency: our id is the queue's id, so one job cannot be
    # queued twice (ADR-004).
    # #VERIFY: tests/integration/test_job_pipeline.py enqueues an id twice.
    _ = await enqueue_task(pool, "process_audio_job", job_id, _job_id=job_id)


# Upload streaming chunk size (1 MiB).
UPLOAD_CHUNK_SIZE = 1024 * 1024

# Bounds the number of uploads being probed at once (ADR-003).
API_PROBE_LIMITER = anyio.CapacityLimiter(8)


def _upload_suffix(filename: str) -> str:
    """Choose the extension of the stored copy of an upload.

    The client's extension is kept only when it names an accepted media type,
    so a name such as ``list.m3u8`` cannot steer how the file is read.

    Args:
        filename (str): Name the client gave the upload.

    Returns:
        str: The lower-case extension, or ``.upload``.
    """
    suffix = Path(filename).suffix.lower()
    return suffix if suffix in SUPPORTED_SUFFIXES else ".upload"


async def _stream_upload_to_temp(
    file: UploadFile,
    temp_path: Path,
    max_bytes: int,
) -> int:
    """Stream an upload to disk in bounded chunks, enforcing a hard size cap.

    Avoids buffering the entire body in memory and does not trust the
    client-supplied ``Content-Length``: the cap is enforced on bytes actually
    read.

    Args:
        file (UploadFile): The incoming upload.
        temp_path (Path): Destination path (already created).
        max_bytes (int): Maximum permitted size in bytes.

    Returns:
        int: Number of bytes written.

    Raises:
        CodedHTTPError: 413 if the stream exceeds ``max_bytes``.
    """
    bytes_written = 0
    async with await anyio.open_file(temp_path, "wb") as out:
        while chunk := await file.read(UPLOAD_CHUNK_SIZE):
            bytes_written += len(chunk)
            if bytes_written > max_bytes:
                raise CodedHTTPError(
                    status.HTTP_413_CONTENT_TOO_LARGE,
                    f"File too large. Maximum size is {settings.audio_max_file_size_mb} MB",
                    ErrorCode.FILE_TOO_LARGE,
                )
            await out.write(chunk)
    return bytes_written


def _resolve_options(
    language: str | None, provider: str | None, keyterms: list[str] | None
) -> tuple[str, str, tuple[str, ...]]:
    """Fill in defaults and refuse options no vendor request could use.

    Key terms over the limits raise ``ValidationError`` from
    ``parse_keyterms``, which is answered with 422.

    Args:
        language (str | None): Requested language; None uses the setting.
        provider (str | None): Requested vendor; None uses the setting.
        keyterms (list[str] | None): Requested terms, added to the configured
            ones.

    Returns:
        tuple[str, str, tuple[str, ...]]: Language, vendor and key terms.

    Raises:
        CodedHTTPError: 422 for an unknown vendor or a malformed language.
    """
    chosen_language = (language or "").strip() or settings.asr_language
    if not LANGUAGE_PATTERN.fullmatch(chosen_language):
        raise CodedHTTPError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "language must be a code such as en or pt-BR, or multi",
            RequestErrorCode.INVALID_REQUEST,
        )
    chosen_provider = (provider or "").strip().lower() or settings.asr_provider
    if chosen_provider not in PROVIDER_NAMES:
        raise CodedHTTPError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"provider must be one of {', '.join(PROVIDER_NAMES)}",
            RequestErrorCode.INVALID_REQUEST,
        )
    requested = parse_keyterms(keyterms)
    # The combined list has to fit the limits too.
    return (
        chosen_language,
        chosen_provider,
        parse_keyterms([settings.asr_keyterms, *requested]),
    )


def _resolve_identifier(value: str | None, field: str, job_id: str) -> str:
    """Read a caller's identifier, or stand the job identifier in for it.

    It is checked here, before the file is stored or anything is paid for,
    because the transcript metadata only holds UUIDs.

    Args:
        value (str | None): What the caller sent.
        field (str): Name of the form field.
        job_id (str): Identifier of the job being made.

    Returns:
        str: The UUID in its usual form.

    Raises:
        CodedHTTPError: 422 if the caller sent something that is not a UUID.
    """
    if value is None or not value.strip():
        return job_id
    written = value.strip().lower()
    try:
        parsed = uuid.UUID(written)
    except ValueError:
        parsed = None
    # uuid.UUID also reads "+", "_" and stray braces, and would hand back an
    # identifier the caller never sent.
    if parsed is None or written not in {
        str(parsed),
        parsed.hex,
        f"urn:uuid:{parsed}",
        f"{{{parsed}}}",
    }:
        raise CodedHTTPError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{field} must be a UUID",
            RequestErrorCode.INVALID_REQUEST,
        )
    return str(parsed)


def _resolve_callback(url: str | None) -> str | None:
    """Refuse a callback URL nothing will be sent to, before any work.

    Args:
        url (str | None): What the caller sent.

    Returns:
        str | None: The URL, or None if there is none.

    Raises:
        CodedHTTPError: 422 if callbacks are off or the URL is not allowed.
    """
    if url is None or not url.strip():
        return None
    try:
        _ = check_callback_url(url.strip())
    except CallbackRefusedError as exc:
        raise CodedHTTPError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, exc.message, str(exc.error_code)
        ) from None
    return url.strip()


def _identifiers(job: JobRecord) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """Read the identifiers a job was submitted with.

    Args:
        job (JobRecord): The job record.

    Returns:
        tuple[uuid.UUID | None, uuid.UUID | None]: Document and trace
        identifiers; None where the record holds none that can be read.
    """
    values = job.get("input")
    stored = cast("dict[str, object]", values) if isinstance(values, dict) else {}
    found: list[uuid.UUID | None] = []
    for field in ("document_id", "trace_id"):
        try:
            found.append(uuid.UUID(str(stored.get(field))))
        except ValueError:
            found.append(None)
    return found[0], found[1]


@router.post(
    "/process",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ProcessAudioResponse,
    summary="Submit audio for processing",
    description="Upload an audio or video file for transcription processing.",
    responses=_error_responses(400, 401, 413, 422, 429, 500),
    dependencies=[Depends(rate_limit)],
)
async def process_audio(
    request: Request,
    *,
    file: Annotated[UploadFile, File(description="Audio or video file to process")],
    document_id: Annotated[
        str | None,
        Form(description="UUID of the source document; the job id if omitted"),
    ] = None,
    trace_id: Annotated[
        str | None,
        Form(description="UUID of the pipeline run; the job id if omitted"),
    ] = None,
    enable_diarization: Annotated[
        bool,
        Form(description="Enable speaker diarization"),
    ] = True,
    enable_summarization: Annotated[
        bool,
        Form(description="Ask the vendor for a summary (English only)"),
    ] = False,
    language: Annotated[
        str | None,
        Form(description="Language code (e.g., 'en', 'es') or 'multi'"),
    ] = None,
    provider: Annotated[
        str | None,
        Form(description="Speech-to-text vendor, deepgram or elevenlabs"),
    ] = None,
    keyterms: Annotated[
        list[str] | None,
        Form(description="Names and terms to expect; repeat or separate by commas"),
    ] = None,
    callback_url: Annotated[
        str | None,
        Form(
            description=(
                "Where to POST each status change. The host must be one the "
                "operator allows."
            )
        ),
    ] = None,
    cross_check: Annotated[
        bool,
        Form(
            description=(
                "Also send the audio to the second vendor, at a second fee, and "
                "list in review.json where the two transcripts differ"
            )
        ),
    ] = False,
) -> ProcessAudioResponse:
    """Submit an audio file for transcription processing.

    The file is validated and queued for asynchronous processing.
    Returns a job ID that can be used to check status and retrieve results.

    Args:
        request (Request): FastAPI request object.
        file (Annotated[UploadFile, File(description='Audio or video file to process')]): Uploaded audio or video file.
        document_id (Annotated[str | None, Form(description='UUID of the source document; the job id if omitted')]): Ingest's identifier of the document.
        trace_id (Annotated[str | None, Form(description='UUID of the pipeline run; the job id if omitted')]): Identifier of the pipeline run.
        enable_diarization (Annotated[bool, Form(description='Enable speaker diarization')]): Whether to identify speakers.
        enable_summarization (Annotated[bool, Form(description='Ask the vendor for a summary (English only)')]): Whether to generate a summary.
        language (Annotated[str | None, Form(description="Language code (e.g., 'en', 'es') or 'multi'")]): Language of the recording.
        provider (Annotated[str | None, Form(description='Speech-to-text vendor, deepgram or elevenlabs')]): Vendor to use.
        keyterms (Annotated[list[str] | None, Form(description='Names and terms to expect; repeat or separate by commas')]): Terms the vendor should expect.
        callback_url (Annotated[str | None, Form(description='Where to POST each status change. The host must be one the operator allows.')]): Receives a POST at each state change.
        cross_check (Annotated[bool, Form(description='Also send the audio to the second vendor, at a second fee, and list in review.json where the two transcripts differ')]): Whether to ask the second vendor too.

    Returns:
        ProcessAudioResponse: ProcessAudioResponse with job_id and status URL.

    Raises:
        CodedHTTPError: If the request or the file is refused.
        ProjectBaseError: If the file is not usable audio.
        Exception: Propagated internally from enqueue failures; always caught by
            the outer handler and re-raised as a 500, never reaching the caller.
            Documented to satisfy pydoclint DOC503 (body raises it).
    """
    if not file.filename:
        raise CodedHTTPError(
            status.HTTP_400_BAD_REQUEST,
            "No filename provided",
            RequestErrorCode.INVALID_REQUEST,
        )
    chosen_language, chosen_provider, terms = _resolve_options(
        language, provider, keyterms
    )
    callback = _resolve_callback(callback_url)

    job_id = str(uuid.uuid4())
    document = _resolve_identifier(document_id, "document_id", job_id)
    trace = _resolve_identifier(trace_id, "trace_id", job_id)
    logger.info(
        "audio_upload_received",
        job_id=job_id,
        document_id=document,
        trace_id=trace,
        content_type=file.content_type,
        provider=chosen_provider,
        enable_diarization=enable_diarization,
        enable_summarization=enable_summarization,
        keyterm_count=len(terms),
        cross_check=cross_check,
    )

    temp_dir = Path(settings.audio_temp_dir)
    temp_path = upload_path(temp_dir, job_id, _upload_suffix(file.filename))
    success = False
    try:
        await anyio.Path(temp_dir).mkdir(mode=0o700, parents=True, exist_ok=True)
        await anyio.Path(temp_path).touch(mode=0o600, exist_ok=False)

        # Stream the upload to disk with a hard size cap (do not buffer the
        # entire body in memory or trust the client Content-Length header).
        file_size_bytes = await _stream_upload_to_temp(
            file, temp_path, settings.max_file_size_bytes
        )

        converter = AudioConverter()
        # #CRITICAL: concurrency: probing runs ffprobe and, for a file with no
        # stated duration, reads through it. Keep that off the loop.
        # #VERIFY: each subprocess has its own timeout, so an abandoned thread
        # still ends.
        audio_info = await anyio.to_thread.run_sync(
            partial(converter.validate_file, temp_path),
            abandon_on_cancel=True,
            limiter=API_PROBE_LIMITER,
        )

        job_input = AudioJobInput(
            # The name only: a record holds no server path, and the worker
            # knows the shared directory.
            file_path=temp_path.name,
            original_filename=file.filename,
            file_size_bytes=file_size_bytes,
            content_type=file.content_type or "application/octet-stream",
            enable_diarization=enable_diarization,
            enable_summarization=enable_summarization,
            language=chosen_language,
            callback_url=callback,
            provider=chosen_provider,
            keyterms=terms,
            document_id=document,
            trace_id=trace,
            cross_check=cross_check,
        )

        # Persist the job record to the shared store (single source of truth
        # for both the API and the worker).
        record: dict[str, object] = {
            "id": job_id,
            "status": JobStatus.QUEUED.value,
            "input": job_input.model_dump(mode="json"),
            "progress": None,
            "result": None,
            "error": None,
            "error_code": None,
            "created_at": datetime.now(UTC).isoformat(),
            "completed_at": None,
            "audio_info": {
                "duration_seconds": audio_info.duration_seconds,
                "sample_rate": audio_info.sample_rate,
                "channels": audio_info.channels,
                "codec": audio_info.codec,
                "is_video": audio_info.is_video,
            },
        }
        store = get_job_store(request)
        await store.create(job_id, record)
        callbacks = _callbacks(request)
        values = job_input.model_dump(mode="json")
        # Before the queue has the job, so that the worker's first callback is
        # not likely to arrive ahead of this one.
        callbacks.notify(job_id, values, JobStatus.QUEUED, percent=0)

        try:
            await _maybe_enqueue(request, job_id)
        except Exception:
            # Mark the orphaned record FAILED, then surface the error.
            failure = "Failed to enqueue job for processing"
            if await store.transition(
                job_id,
                from_statuses=NON_TERMINAL_STATUSES,
                to_status=JobStatus.FAILED.value,
                error=failure,
                error_code=ErrorCode.INTERNAL_ERROR.value,
                completed_at=datetime.now(UTC).isoformat(),
            ):
                callbacks.notify(
                    job_id,
                    values,
                    JobStatus.FAILED,
                    percent=100,
                    error_code=ErrorCode.INTERNAL_ERROR.value,
                    message=failure,
                )
            raise

        logger.info(
            "audio_job_queued",
            job_id=job_id,
            duration_seconds=audio_info.duration_seconds,
            is_video=audio_info.is_video,
            enqueued=settings.enqueue_enabled,
        )

        base_url = str(request.base_url).rstrip("/")
        response = ProcessAudioResponse(
            job_id=uuid.UUID(job_id),
            status=JobStatus.QUEUED,
            status_url=f"{base_url}/api/v1/status/{job_id}",
            message=f"Audio file queued for processing. Duration: {audio_info.duration_seconds:.1f}s",
        )
        success = True
        return response  # noqa: TRY300

    except (CodedHTTPError, ProjectBaseError):
        raise
    except Exception as e:
        logger.exception("audio_upload_failed", job_id=job_id)
        raise CodedHTTPError(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Failed to process audio upload",
            ErrorCode.INTERNAL_ERROR,
        ) from e
    finally:
        # On any failure path the upload is orphaned: remove it. On success the
        # job owns it and deletes it when the job ends.
        if not success:
            with anyio.CancelScope(shield=True):
                await anyio.Path(temp_path).unlink(missing_ok=True)


async def _load_job(request: Request, job_id: str) -> JobRecord:
    """Read a job, declaring it lost if nothing can finish it any more.

    Args:
        request (Request): The incoming request.
        job_id (str): Unique job identifier.

    Returns:
        JobRecord: The job record.

    Raises:
        CodedHTTPError: 404 if there is no such job.
    """
    store = get_job_store(request)
    job = await store.get(job_id)
    if job is None:
        raise CodedHTTPError(
            status.HTTP_404_NOT_FOUND,
            f"Job not found: {job_id}",
            RequestErrorCode.NOT_FOUND,
        )
    return await fail_if_lost(
        job_id, job, store, _arq_pool(request), _callbacks(request)
    )


def _require_completed(job: JobRecord) -> None:
    """Refuse to give results of a job that has none.

    Args:
        job (JobRecord): The job record.

    Raises:
        CodedHTTPError: 400, with the job's own code and message if it failed.
    """
    if job["status"] == JobStatus.COMPLETED.value:
        return
    detail = f"Job not completed. Current status: {job['status']}"
    code: str = RequestErrorCode.NOT_COMPLETED
    if job["status"] == JobStatus.FAILED.value:
        detail = f"{detail}. {job.get('error') or ''}".strip()
        code = str(job.get("error_code") or ErrorCode.INTERNAL_ERROR)
    raise CodedHTTPError(status.HTTP_400_BAD_REQUEST, detail, code)


@router.get(
    "/status/{job_id}",
    status_code=status.HTTP_200_OK,
    response_model=JobStatusResponse,
    summary="Check job status",
    description="Get the current status of an audio processing job.",
    responses=_error_responses(401, 404),
)
async def get_job_status(
    request: Request,
    job_id: str,
) -> JobStatusResponse:
    """Get the status of an audio processing job.

    Args:
        request (Request): FastAPI request object.
        job_id (str): Unique job identifier.

    Returns:
        JobStatusResponse: JobStatusResponse with current status and progress.
    """
    job = await _load_job(request, job_id)

    # Build result URL if completed
    result_url: str | None = None
    if job["status"] == JobStatus.COMPLETED.value:
        base_url = str(request.base_url).rstrip("/")
        result_url = f"{base_url}/api/v1/results/{job_id}"

    # Parse dates defensively: a corrupt/legacy timestamp must not 500 a status
    # check (created_at falls back to now; completed_at falls back to None).
    created_at = _parse_iso(job.get("created_at")) or datetime.now(UTC)

    progress: AudioJobProgress | None = None
    progress_data = job.get("progress")
    if progress_data and isinstance(progress_data, dict):
        values = cast("dict[str, object]", progress_data)
        progress = AudioJobProgress(
            stage=str(values.get("stage", "unknown")),
            percent_complete=int(cast("int", values.get("percent_complete", 0))),
            message=str(values.get("message", "")),
            started_at=_parse_iso(values.get("started_at")),
            updated_at=_parse_iso(values.get("updated_at")) or created_at,
        )

    document, trace = _identifiers(job)
    return JobStatusResponse(
        job_id=uuid.UUID(job_id),
        status=JobStatus(str(job["status"])),
        document_id=document,
        trace_id=trace,
        progress=progress,
        result_url=result_url,
        error=str(job["error"]) if job.get("error") else None,
        error_code=str(job["error_code"]) if job.get("error_code") else None,
        attempt=cast("int | None", job.get("attempt")),
        max_attempts=cast("int | None", job.get("max_attempts")),
        created_at=created_at,
        completed_at=_parse_iso(job.get("completed_at")),
    )


@router.get(
    "/results/{job_id}",
    status_code=status.HTTP_200_OK,
    response_model=JobResultsResponse,
    summary="Get job results",
    description="Get the complete results of a finished audio processing job.",
    responses=_error_responses(400, 401, 404),
)
async def get_job_results(
    request: Request,
    job_id: str,
) -> JobResultsResponse:
    """Get the complete results of a finished job.

    Args:
        request (Request): FastAPI request object.
        job_id (str): Unique job identifier.

    Returns:
        JobResultsResponse: Transcript facts, quality and artifact URLs.

    Raises:
        CodedHTTPError: If job not found, not completed or without results.
    """
    job = await _load_job(request, job_id)
    _require_completed(job)

    stored = job.get("result")
    if not stored:
        raise CodedHTTPError(
            status.HTTP_404_NOT_FOUND,
            "Results not available",
            RequestErrorCode.NOT_FOUND,
        )
    result = JobResult.model_validate(stored)

    base_url = str(request.base_url).rstrip("/")
    files = ArtifactStore(Path(settings.artifact_dir))
    artifacts = {
        ARTIFACT_KEYS[name]: f"{base_url}/api/v1/artifacts/{job_id}/{name}"
        for name in result.artifacts
        if files.path(job_id, name) is not None
    }

    document, trace = _identifiers(job)
    return JobResultsResponse(
        job_id=job_id,
        status=JobStatus.COMPLETED,
        document_id=document,
        trace_id=trace,
        processing=ProcessingTimes(
            created_at=_parse_iso(job.get("created_at")),
            completed_at=_parse_iso(job.get("completed_at")),
        ),
        transcription=result.transcription,
        quality=result.quality,
        artifacts=artifacts,
        result=result,
        cross_check=result.cross_check,
    )


@router.get(
    "/artifacts/{job_id}/{artifact_name}",
    status_code=status.HTTP_200_OK,
    response_model=None,
    response_class=FileResponse,
    summary="Download artifact",
    description="Download a specific artifact from a completed job.",
    responses=_error_responses(400, 401, 404),
)
async def get_artifact(
    request: Request,
    job_id: str,
    artifact_name: str,
) -> FileResponse:
    """Download a specific artifact from a completed job.

    Available artifacts:
    - docling_dom.json: Docling DOM document format
    - transcript.txt: Plain text with timestamps and speakers
    - transcript_simple.txt: Plain text without timestamps
    - transcript.srt: SRT subtitle format
    - transcript.vtt: WebVTT subtitle format
    - transcript.html: Accessible HTML transcript
    - review.json: Passages worth checking against the audio
    - TranscriptMetadata.json: Provenance of the transcript

    Args:
        request (Request): FastAPI request object.
        job_id (str): Unique job identifier.
        artifact_name (str): Name of the artifact to download.

    Returns:
        FileResponse: The file from the job's folder.

    Raises:
        CodedHTTPError: If job not found, not completed, or artifact unavailable.
    """
    job = await _load_job(request, job_id)
    _require_completed(job)

    if artifact_name not in ARTIFACT_CONTENT_TYPES:
        raise CodedHTTPError(
            status.HTTP_400_BAD_REQUEST,
            f"Unknown artifact: {artifact_name}. Available: {list(ARTIFACT_CONTENT_TYPES)}",
            RequestErrorCode.INVALID_REQUEST,
        )
    path = ArtifactStore(Path(settings.artifact_dir)).path(job_id, artifact_name)
    if path is None:
        raise CodedHTTPError(
            status.HTTP_404_NOT_FOUND,
            f"Artifact '{artifact_name}' not found",
            RequestErrorCode.NOT_FOUND,
        )

    logger.info("artifact_downloaded", job_id=job_id, artifact_name=artifact_name)
    return FileResponse(
        path,
        media_type=ARTIFACT_CONTENT_TYPES[artifact_name],
        filename=artifact_name,
    )
