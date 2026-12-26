"""The stages of a job, as plain blocking functions.

Each stage runs in a worker thread, so the event loop stays free. A stage takes
and returns data and files only; the job record is written by the caller.

A thread cannot be cancelled. When the caller gives up on a stage (time limit,
worker shutdown) it sets ``stop`` and leaves the thread running; a stage that
writes files checks ``stop`` when it ends and removes them again.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from audio_processor.asr.factory import PROVIDER_NAMES, create_provider
from audio_processor.asr.raw_store import DamagedResponseError, RawStore
from audio_processor.asr.service import run_transcription
from audio_processor.core.config import settings
from audio_processor.core.exceptions import (
    AudioProcessorError,
    ErrorCode,
    JobTimeoutError,
    ProjectBaseError,
    TranscriptionError,
    ValidationError,
)
from audio_processor.core.failures import describe_failure
from audio_processor.core.job_files import remove_work_dir, work_dir
from audio_processor.core.models import JobCrossCheck, JobResult, JobTranscription
from audio_processor.services.audio_converter import AudioConverter
from audio_processor.services.quality_assessor import QualityAssessor, is_silent
from audio_processor.services.transcript_formatter import render_artifacts
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable
    from pathlib import Path

    from audio_processor.asr.base import ASRRequest, TranscriptionOutcome
    from audio_processor.core.artifact_store import ArtifactStore
    from audio_processor.core.models import (
        ArtifactContext,
        AudioQualityMetrics,
        PreparedAudio,
        TranscriptionResult,
    )
from audio_processor.jobs.deadline import StageDeadline

logger = get_logger(__name__)

CROSS_CHECK_TIMED_OUT: Final = "The second vendor did not answer in the time left"
# Kept back from the second vendor so that writing the files still fits.
_WRITE_RESERVE_SHARE: Final = 0.1
_MAX_WRITE_RESERVE_SECONDS: Final = 120.0


@dataclass(frozen=True, slots=True)
class CrossCheckRun:
    """The second vendor's part of a job.

    Attributes:
        result (TranscriptionResult | None): Its transcript, if there is one.
        facts (JobCrossCheck): What the job reports about it.
    """

    result: TranscriptionResult | None
    facts: JobCrossCheck


def prepare_audio(
    upload: Path,
    temp_dir: Path,
    job_id: str,
    *,
    deadline: StageDeadline,
    stop: threading.Event,
) -> tuple[PreparedAudio, str]:
    """Convert the upload into the file a vendor is sent.

    Args:
        upload (Path): The uploaded file.
        temp_dir (Path): Directory the job's working directory is made in.
        job_id (str): Job identifier.
        deadline (StageDeadline): The attempt's time budget.
        stop (threading.Event): Set when the attempt is over.

    Returns:
        tuple[PreparedAudio, str]: The prepared file and the upload's SHA-256.

    Raises:
        AudioProcessorError: If the upload is gone.
        JobTimeoutError: If the budget ran out.
        ProjectBaseError: If the upload is not usable audio or cannot be
            converted.
    """
    target = work_dir(temp_dir, job_id)
    try:
        try:
            with upload.open("rb") as stream:
                source_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        except FileNotFoundError:
            msg = "The uploaded file is no longer available to the worker"
            raise AudioProcessorError(
                msg, error_code=ErrorCode.INTERNAL_ERROR
            ) from None
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            prepared = AudioConverter(temp_dir=str(target)).prepare(
                upload,
                target / f"{job_id}.converted.flac",
                timeout_seconds=deadline.remaining(),
            )
        except ProjectBaseError as exc:
            if deadline.expired:
                raise JobTimeoutError from exc
            raise
        return prepared, source_sha256
    finally:
        if stop.is_set():
            remove_work_dir(temp_dir, job_id)


def assess_audio(audio: Path) -> AudioQualityMetrics:
    """Measure the prepared audio and stop a silent recording.

    Args:
        audio (Path): The prepared file.

    Returns:
        AudioQualityMetrics: The measurements.

    Raises:
        ValidationError: With ``QUALITY_TOO_LOW`` if there is nothing to hear,
            so that no paid call is made.
    """
    metrics = QualityAssessor().assess(audio)
    if is_silent(metrics):
        msg = "The recording is silent, so it was not sent for transcription"
        raise ValidationError(msg, field="file", error_code=ErrorCode.QUALITY_TOO_LOW)
    return metrics


def _backoff(deadline: StageDeadline, stop: threading.Event) -> Callable[[float], None]:
    """Make the wait used between vendor attempts.

    Args:
        deadline (StageDeadline): The attempt's time budget.
        stop (threading.Event): Set when the attempt is over.

    Returns:
        Callable[[float], None]: Waits, and raises instead of letting another
            request start too late or for an attempt that is over.
    """

    def wait(seconds: float) -> None:
        if seconds >= deadline.remaining() or stop.wait(seconds):
            raise JobTimeoutError

    return wait


def transcribe(
    audio: PreparedAudio,
    request: ASRRequest,
    provider_name: str | None,
    raw_dir: Path,
    *,
    deadline: StageDeadline,
    stop: threading.Event,
    hear_until: StageDeadline | None = None,
) -> TranscriptionOutcome:
    """Get the transcript, paying for it at most once.

    Args:
        audio (PreparedAudio): The prepared file.
        request (ASRRequest): What the job asked for.
        provider_name (str | None): Vendor; None uses the configured one.
        raw_dir (Path): Where the vendor's response is saved.
        deadline (StageDeadline): The time in which a request may be sent.
        stop (threading.Event): Set when the attempt is over.
        hear_until (StageDeadline | None): How long a request that was sent
            may stay silent, if that is longer than the deadline.

    Returns:
        TranscriptionOutcome: The transcript and how it was obtained.
    """
    # No request starts once the deadline has passed, and the wait for a
    # response must not outlast the job.
    left = deadline.remaining()
    if hear_until is not None:
        left = hear_until.remaining()
    timeout = min(settings.asr_timeout_seconds, left)
    provider = create_provider(
        settings.model_copy(update={"asr_timeout_seconds": timeout}), provider_name
    )
    return run_transcription(
        provider,
        audio,
        request,
        store=RawStore(raw_dir),
        max_attempts=settings.asr_max_attempts,
        sleep=_backoff(deadline, stop),
        # The folder is this job's, and a job's upload and options never change.
        reuse_any_saved=True,
    )


def second_vendor(primary: str | None) -> str:
    """Name the vendor a cross-check asks: the one the job does not use.

    Args:
        primary (str | None): The job's vendor; None means the configured one.

    Returns:
        str: The other vendor.
    """
    chosen = (primary or settings.asr_provider).strip().lower()
    return next(name for name in PROVIDER_NAMES if name != chosen)


def require_second_vendor(primary: str | None, raw_dir: Path) -> None:
    """Refuse a cross-check without a second key before anything is paid for.

    Once the first vendor's response is saved the job is not refused any more,
    because that would lose work that was paid for. The cross-check then fails
    by itself. The refusal is ``require_second_key``'s.

    Args:
        primary (str | None): The job's vendor; None means the configured one.
        raw_dir (Path): Where the job's vendor responses are saved.
    """
    try:
        if RawStore(raw_dir).load_latest(
            (primary or settings.asr_provider).strip().lower()
        ):
            return
    except DamagedResponseError:
        return  # Something was paid for; the transcription stage reports it.
    require_second_key(primary)


def require_second_key(primary: str | None) -> None:
    """Refuse a cross-check whose second vendor has no usable key.

    Args:
        primary (str | None): The job's vendor; None means the configured one.

    Raises:
        TranscriptionError: With ``ASR_NOT_CONFIGURED`` if the key is missing
            or unusable.
    """
    vendor = second_vendor(primary)
    try:
        _ = create_provider(settings, vendor)
    except TranscriptionError as exc:
        msg = f"The cross-check needs a second vendor. {exc.message}"
        raise TranscriptionError(
            msg, service_name=vendor, error_code=ErrorCode.ASR_NOT_CONFIGURED
        ) from None


def cross_check_deadline(deadline: StageDeadline) -> StageDeadline:
    """Give the second vendor what is left, less the time to write the files.

    It never raises: the first transcript is paid for by now, so an attempt
    whose budget ran out only leaves nothing for the second vendor. The command
    line writes its files without a time limit, and would lose them otherwise.

    Args:
        deadline (StageDeadline): The attempt's time budget.

    Returns:
        StageDeadline: The second vendor's budget, possibly already used up.
    """
    reserve = min(
        _MAX_WRITE_RESERVE_SECONDS,
        settings.job_timeout_seconds * _WRITE_RESERVE_SHARE,
    )
    try:
        left = deadline.remaining()
    except JobTimeoutError:
        left = 0.0
    return StageDeadline(left - reserve)


def failed_cross_check(vendor: str, code: ErrorCode, message: str) -> CrossCheckRun:
    """Report a cross-check that got no second transcript.

    Args:
        vendor (str): The second vendor.
        code (ErrorCode): Why.
        message (str): The same in words, safe to show.

    Returns:
        CrossCheckRun: Without a result.
    """
    logger.warning("cross_check_failed", provider=vendor, error_code=code.value)
    facts = JobCrossCheck(
        provider=vendor, transcribed=False, error_code=code.value, error=message
    )
    return CrossCheckRun(result=None, facts=facts)


def run_cross_check(
    audio: PreparedAudio,
    request: ASRRequest,
    primary: str | None,
    raw_dir: Path,
    *,
    deadline: StageDeadline,
    stop: threading.Event,
    hear_until: StageDeadline | None = None,
) -> CrossCheckRun:
    """Get the second vendor's transcript, paying for it at most once.

    The first transcript is already paid for, so a failure here is reported and
    never raised (ADR-012).

    Args:
        audio (PreparedAudio): The prepared file, as the first vendor got it.
        request (ASRRequest): What the job asked of the first vendor.
        primary (str | None): The job's vendor.
        raw_dir (Path): Where the job's vendor responses are saved.
        deadline (StageDeadline): The second vendor's budget.
        stop (threading.Event): Set when the attempt is over.
        hear_until (StageDeadline | None): How long a request that was sent
            may stay silent, if that is longer than the budget.

    Returns:
        CrossCheckRun: The transcript, or why there is none.
    """
    vendor = second_vendor(primary)
    # Only the words are compared, so nothing else is asked, or paid, for.
    words_only = replace(request, diarize=False, summarize=False)
    try:
        outcome = transcribe(
            audio,
            words_only,
            vendor,
            raw_dir,
            deadline=deadline,
            stop=stop,
            hear_until=hear_until,
        )
    except JobTimeoutError as stopped:
        # A refusal that left no time to ask again is reported as itself.
        if isinstance(refusal := stopped.__cause__, TranscriptionError):
            code, message = describe_failure(refusal, stage="transcribing")
            return failed_cross_check(vendor, code, message)
        return failed_cross_check(vendor, ErrorCode.ASR_TIMEOUT, CROSS_CHECK_TIMED_OUT)
    except Exception as exc:  # noqa: BLE001 - the first transcript must survive
        code, message = describe_failure(exc, stage="transcribing")
        return failed_cross_check(vendor, code, message)
    metadata = outcome.result.metadata
    facts = JobCrossCheck(
        provider=vendor,
        transcribed=True,
        model=metadata.model,
        cost_usd=metadata.cost_usd,
        vendor_requests=outcome.attempts,
        reused_saved_response=outcome.reused,
    )
    return CrossCheckRun(result=outcome.result, facts=facts)


def write_outputs(
    result: TranscriptionResult,
    context: ArtifactContext,
    store: ArtifactStore,
    job_id: str,
) -> tuple[str, ...]:
    """Render the output files and write them to disk.

    Args:
        result (TranscriptionResult): The transcript.
        context (ArtifactContext): What else the files record.
        store (ArtifactStore): Where the files go.
        job_id (str): Job identifier.

    Returns:
        tuple[str, ...]: Names of the files written.
    """
    return store.write(job_id, render_artifacts(result, context))


def summarize_job(
    outcome: TranscriptionOutcome,
    quality: AudioQualityMetrics,
    artifacts: tuple[str, ...],
    cross_check: CrossCheckRun | None = None,
) -> JobResult:
    """Collect the facts a finished job reports.

    Args:
        outcome (TranscriptionOutcome): The transcript and how it was obtained.
        quality (AudioQualityMetrics): Measurements of the audio.
        artifacts (tuple[str, ...]): Names of the files written.
        cross_check (CrossCheckRun | None): The second vendor's part, if asked.

    Returns:
        JobResult: The summary kept in the job record.
    """
    result = outcome.result
    metadata = result.metadata
    return JobResult(
        transcription=JobTranscription(
            provider=metadata.provider,
            model=metadata.model,
            language=metadata.language,
            word_count=metadata.word_count,
            speaker_count=len(result.speakers),
            duration_seconds=metadata.duration_seconds,
            duration_ms=round(metadata.duration_seconds * 1000),
            confidence_mean=metadata.confidence_mean,
            cost_usd=metadata.cost_usd,
            processing_time_seconds=metadata.processing_time_seconds,
            vendor_requests=outcome.attempts,
            reused_saved_response=outcome.reused,
        ),
        quality=quality,
        artifacts=artifacts,
        cross_check=None if cross_check is None else cross_check.facts,
    )
