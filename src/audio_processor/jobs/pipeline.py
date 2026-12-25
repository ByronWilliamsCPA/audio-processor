"""The stages of a job, as plain blocking functions.

Each stage runs in a worker thread, so the event loop stays free. A stage takes
and returns data and files only; the job record is written by the caller.

A thread cannot be cancelled. When the caller gives up on a stage (time limit,
worker shutdown) it sets ``stop`` and leaves the thread running; a stage that
writes files checks ``stop`` when it ends and removes them again.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from audio_processor.asr.factory import create_provider
from audio_processor.asr.raw_store import RawStore
from audio_processor.asr.service import run_transcription
from audio_processor.core.config import settings
from audio_processor.core.exceptions import (
    AudioProcessorError,
    ErrorCode,
    JobTimeoutError,
    ProjectBaseError,
    ValidationError,
)
from audio_processor.core.job_files import remove_work_dir, work_dir
from audio_processor.core.models import JobResult, JobTranscription
from audio_processor.services.audio_converter import AudioConverter
from audio_processor.services.quality_assessor import QualityAssessor, is_silent
from audio_processor.services.transcript_formatter import render_artifacts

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
) -> TranscriptionOutcome:
    """Get the transcript, paying for it at most once.

    Args:
        audio (PreparedAudio): The prepared file.
        request (ASRRequest): What the job asked for.
        provider_name (str | None): Vendor; None uses the configured one.
        raw_dir (Path): Where the vendor's response is saved.
        deadline (StageDeadline): The attempt's time budget.
        stop (threading.Event): Set when the attempt is over.

    Returns:
        TranscriptionOutcome: The transcript and how it was obtained.
    """
    # The wait for a response must not outlast the job.
    timeout = min(settings.asr_timeout_seconds, deadline.remaining())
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
) -> JobResult:
    """Collect the facts a finished job reports.

    Args:
        outcome (TranscriptionOutcome): The transcript and how it was obtained.
        quality (AudioQualityMetrics): Measurements of the audio.
        artifacts (tuple[str, ...]): Names of the files written.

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
    )
