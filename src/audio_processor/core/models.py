"""Core data models for audio processing.

This module defines the Pydantic models used throughout the audio processing
pipeline for jobs, transcription results, speakers, and quality metrics.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal  # noqa: TC003 - Required at runtime for Pydantic
from enum import StrEnum
from pathlib import Path  # noqa: TC003 - Required at runtime for Pydantic
from typing import Final
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


def _utc_now() -> datetime:
    """Get current UTC time (timezone-aware).

    Returns:
        datetime: Current datetime in UTC with timezone info attached.
    """
    return datetime.now(UTC)


class JobStatus(StrEnum):
    """Status of an audio processing job."""

    PENDING = "pending"
    QUEUED = "queued"
    PREPROCESSING = "preprocessing"
    TRANSCRIBING = "transcribing"
    POSTPROCESSING = "postprocessing"
    COMPLETED = "completed"
    FAILED = "failed"


# A job that reaches one of these never changes again.
TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    {JobStatus.COMPLETED.value, JobStatus.FAILED.value}
)
NON_TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    status.value for status in JobStatus if status.value not in TERMINAL_STATUSES
)


class AudioFormat(StrEnum):
    """Supported audio file formats."""

    MP3 = "mp3"
    WAV = "wav"
    M4A = "m4a"
    FLAC = "flac"
    OGG = "ogg"
    WEBM = "webm"
    # Video formats (audio extraction)
    MP4 = "mp4"
    MOV = "mov"
    AVI = "avi"
    MKV = "mkv"


class QualityLevel(StrEnum):
    """Audio quality assessment level."""

    EXCELLENT = "excellent"
    GOOD = "good"
    FAIR = "fair"
    POOR = "poor"


class UtteranceKind(StrEnum):
    """What an utterance records."""

    SPEECH = "speech"
    AUDIO_EVENT = "audio_event"


def speaker_id(index: int) -> str:
    """Build the provider-neutral identifier for a diarized speaker.

    Args:
        index (int): Zero-based speaker number reported by the vendor.

    Returns:
        str: Identifier such as ``speaker_0``.
    """
    return f"speaker_{index}"


def speaker_label(identifier: str) -> str:
    """Turn a speaker identifier into the label shown to readers.

    Args:
        identifier (str): Identifier such as ``speaker_0``.

    Returns:
        str: ``Speaker 1`` for ``speaker_0``; other identifiers are unchanged.
    """
    prefix, _, number = identifier.rpartition("_")
    if prefix == "speaker" and number.isdigit():
        return f"Speaker {int(number) + 1}"
    return identifier


def utterance_id(position: int) -> str:
    """Build the deterministic identifier of an utterance.

    Args:
        position (int): One-based position of the utterance in time order.

    Returns:
        str: Identifier such as ``utt-00001``.
    """
    return f"utt-{position:05d}"


# =============================================================================
# Word and Utterance Models
# =============================================================================


class Word(BaseModel):
    """A single transcribed word with timing information.

    Attributes:
        model_config: Pydantic model configuration.
        word (str): The transcribed word text.
        start (float): Start time in seconds.
        end (float): End time in seconds.
        confidence (float | None): Vendor confidence (0.0 to 1.0), if reported.
        speaker (str | None): Speaker identifier, or None when unknown.
        punctuated_word (str | None): Word with punctuation applied.
    """

    model_config = ConfigDict(frozen=True)

    word: str
    start: float
    end: float
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    speaker: str | None = None
    punctuated_word: str | None = None


class Utterance(BaseModel):
    """A continuous speech segment from a single speaker.

    Attributes:
        model_config: Pydantic model configuration.
        id (str): Deterministic identifier, see ``utterance_id``.
        speaker (str | None): Speaker identifier, or None when unknown.
        start (float): Start time in seconds.
        end (float): End time in seconds.
        text (str): Full text of the utterance.
        confidence (float | None): Average word confidence, if reported.
        words (tuple[Word, ...]): List of words in this utterance.
        kind (UtteranceKind): Speech, or a non-speech audio event.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    speaker: str | None = None
    start: float
    end: float
    text: str
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    words: tuple[Word, ...] = Field(default_factory=tuple)
    kind: UtteranceKind = UtteranceKind.SPEECH

    @property
    def duration(self) -> float:
        """Duration of the utterance in seconds.

        Returns:
            float: Elapsed time between start and end timestamps.
        """
        return self.end - self.start


# =============================================================================
# Speaker Model
# =============================================================================


class Speaker(BaseModel):
    """A speaker identified through diarization.

    Attributes:
        model_config: Pydantic model configuration.
        id (str): Speaker identifier such as ``speaker_0``.
        label (str): Display label (e.g., "Speaker 1").
        total_duration (float): Total speaking time in seconds.
        utterance_count (int): Number of utterances from this speaker.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    total_duration: float = 0.0
    utterance_count: int = 0


# =============================================================================
# Quality Assessment Models
# =============================================================================


class AudioQualityMetrics(BaseModel):
    """Audio quality assessment metrics.

    Attributes:
        model_config: Pydantic model configuration.
        snr_db (float): Signal-to-noise ratio in decibels.
        silence_ratio (float): Percentage of audio that is silence (0.0 to 1.0).
        clipping_ratio (float): Percentage of clipped samples (0.0 to 1.0).
        peak_amplitude (float): Maximum amplitude value.
        rms_level_db (float): RMS level in decibels.
        duration_seconds (float): Total duration of audio.
        sample_rate (int): Sample rate in Hz.
        channels (int): Number of audio channels.
        quality_score (float): Composite quality score (0.0 to 1.0).
        quality_level (QualityLevel): Qualitative assessment level.
        warnings (tuple[str, ...]): List of quality warnings.
    """

    model_config = ConfigDict(frozen=True)

    snr_db: float
    silence_ratio: float = Field(ge=0.0, le=1.0)
    clipping_ratio: float = Field(ge=0.0, le=1.0)
    peak_amplitude: float
    rms_level_db: float
    duration_seconds: float
    sample_rate: int
    channels: int
    quality_score: float = Field(ge=0.0, le=1.0)
    quality_level: QualityLevel
    warnings: tuple[str, ...] = Field(default_factory=tuple)


# =============================================================================
# Prepared Audio
# =============================================================================


class PreparedAudio(BaseModel):
    """The single audio file that is sent to a speech-to-text vendor.

    It covers the full source timeline, so vendor timestamps refer to positions
    in the source recording.

    Attributes:
        model_config: Pydantic model configuration.
        path (Path): Location of the prepared file.
        sha256 (str): Hex digest of the prepared file's bytes.
        duration_seconds (float): Duration of the prepared audio.
        sample_rate (int): Sample rate in Hz.
        channels (int): Number of channels.
        size_bytes (int): Size of the prepared file.
    """

    model_config = ConfigDict(frozen=True)

    path: Path
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    duration_seconds: float = Field(gt=0.0)
    sample_rate: int = Field(gt=0)
    channels: int = Field(gt=0)
    size_bytes: int = Field(gt=0)


# =============================================================================
# Transcription Result Models
# =============================================================================


class TranscriptionMetadata(BaseModel):
    """Metadata about a transcription result.

    Attributes:
        model_config: Pydantic model configuration.
        duration_seconds (float): Duration of the audio in seconds.
        word_count (int): Total number of words transcribed.
        confidence_mean (float | None): Average word confidence, if reported.
        confidence_min (float | None): Lowest word confidence, if reported.
        provider (str): Speech-to-text vendor, for example ``deepgram``.
        model (str): ASR model used for transcription.
        language (str): Detected or specified language code.
        processing_time_seconds (float | None): Time taken for transcription.
        cost_usd (Decimal | None): Estimated cost in USD.
    """

    model_config = ConfigDict(frozen=True)

    duration_seconds: float
    word_count: int
    confidence_mean: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence_min: float | None = Field(default=None, ge=0.0, le=1.0)
    provider: str
    model: str
    language: str = "en"
    processing_time_seconds: float | None = None
    cost_usd: Decimal | None = None


class TranscriptionResult(BaseModel):
    """Complete transcription result from ASR processing.

    Attributes:
        model_config: Pydantic model configuration.
        transcript (str): Full transcript text.
        utterances (tuple[Utterance, ...]): List of speaker-attributed utterances.
        speakers (tuple[Speaker, ...]): List of identified speakers.
        words (tuple[Word, ...]): Flat list of all words with timing.
        summary (str | None): AI-generated summary (if enabled).
        metadata (TranscriptionMetadata): Transcription metadata.
    """

    model_config = ConfigDict(frozen=True)

    transcript: str
    utterances: tuple[Utterance, ...] = Field(default_factory=tuple)
    speakers: tuple[Speaker, ...] = Field(default_factory=tuple)
    words: tuple[Word, ...] = Field(default_factory=tuple)
    summary: str | None = None
    metadata: TranscriptionMetadata


class ArtifactContext(BaseModel):
    """Everything besides the transcript that the output files record.

    Attributes:
        model_config: Pydantic model configuration.
        job_id (str): Job identifier.
        source_filename (str): Name of the uploaded file.
        source_sha256 (str | None): Hex digest of the uploaded file.
        audio_sha256 (str): Hex digest of the audio sent to the vendor.
        audio_duration_seconds (float): Duration of that audio.
        created_at (datetime): When the outputs were produced (UTC).
        quality (AudioQualityMetrics | None): Measured audio quality.
        document_id (str | None): Caller's document identifier, if supplied.
        trace_id (str | None): Caller's trace identifier, if supplied.
        keyterms (tuple[str, ...]): Terms given to the vendor.
        review_budget_seconds (float): Listening time the review queue targets.
        secondary_result (TranscriptionResult | None): Second vendor's result,
            when a cross-check was requested.
        cross_check_failure (str | None): Why a requested cross-check has no
            second transcript, safe to show.
    """

    model_config = ConfigDict(frozen=True)

    job_id: str
    source_filename: str
    source_sha256: str | None = None
    audio_sha256: str
    audio_duration_seconds: float
    created_at: datetime = Field(default_factory=_utc_now)
    quality: AudioQualityMetrics | None = None
    document_id: str | None = None
    trace_id: str | None = None
    keyterms: tuple[str, ...] = ()
    review_budget_seconds: float = Field(default=600.0, ge=0.0)
    secondary_result: TranscriptionResult | None = None
    cross_check_failure: str | None = None


# =============================================================================
# Job Models
# =============================================================================


class AudioJobInput(BaseModel):
    """Input parameters for an audio processing job.

    Attributes:
        model_config: Pydantic model configuration.
        file_path (str): Name of the upload in the shared temp directory.
        original_filename (str): Original name of uploaded file.
        file_size_bytes (int): Size of the file in bytes.
        content_type (str): MIME type of the file.
        enable_diarization (bool): Whether to enable speaker diarization.
        enable_summarization (bool): Whether to generate summary.
        language (str): Language code (e.g., "en", "es").
        callback_url (str | None): Optional webhook URL for completion notification.
        provider (str | None): Speech-to-text vendor; None uses the default.
        keyterms (tuple[str, ...]): Names and terms the vendor should expect.
        document_id (str | None): Ingest's identifier of the document, as a
            UUID. The job identifier stands in when the caller sent none.
        trace_id (str | None): Identifier of the pipeline run, as a UUID, with
            the same stand-in.
        cross_check (bool): Whether to also ask the second vendor and list the
            differences in review.json.
    """

    model_config = ConfigDict(frozen=True)

    file_path: str
    original_filename: str
    file_size_bytes: int
    content_type: str
    enable_diarization: bool = True
    enable_summarization: bool = False
    language: str = "en"
    callback_url: str | None = None
    provider: str | None = None
    keyterms: tuple[str, ...] = ()
    document_id: str | None = None
    trace_id: str | None = None
    cross_check: bool = False


class AudioJobProgress(BaseModel):
    """Progress information for a running job.

    Attributes:
        stage (str): Current processing stage.
        percent_complete (int): Percentage complete (0-100).
        message (str): Human-readable status message.
        started_at (datetime | None): When processing started.
        updated_at (datetime): Last progress update time.
    """

    stage: str
    percent_complete: int = Field(ge=0, le=100)
    message: str
    started_at: datetime | None = None
    updated_at: datetime


class AudioJob(BaseModel):
    """An audio processing job with full state.

    Attributes:
        id (UUID): Unique job identifier.
        status (JobStatus): Current job status.
        input (AudioJobInput): Job input parameters.
        progress (AudioJobProgress | None): Current progress (if processing).
        result (TranscriptionResult | None): Transcription result (if completed).
        quality (AudioQualityMetrics | None): Audio quality metrics (if assessed).
        error (str | None): Error message (if failed).
        created_at (datetime): Job creation timestamp.
        completed_at (datetime | None): Job completion timestamp.
        processing_time_seconds (float | None): Total processing time.
    """

    id: UUID = Field(default_factory=uuid4)
    status: JobStatus = JobStatus.PENDING
    input: AudioJobInput
    progress: AudioJobProgress | None = None
    result: TranscriptionResult | None = None
    quality: AudioQualityMetrics | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)
    completed_at: datetime | None = None
    processing_time_seconds: float | None = None


# =============================================================================
# API Request/Response Models
# =============================================================================


class ProcessAudioRequest(BaseModel):
    """Request body for audio processing submission.

    Attributes:
        enable_diarization (bool): Whether to enable speaker diarization.
        enable_summarization (bool): Whether to generate summary.
        language (str): Language code for transcription.
        callback_url (str | None): Optional webhook for completion notification.
    """

    enable_diarization: bool = True
    enable_summarization: bool = False
    language: str = "en"
    callback_url: str | None = None


class ProcessAudioResponse(BaseModel):
    """Response for successful audio submission.

    Attributes:
        job_id (UUID): Unique identifier for the submitted job.
        status (JobStatus): Initial job status.
        status_url (str): URL to check job status.
        message (str): Confirmation message.
    """

    job_id: UUID
    status: JobStatus
    status_url: str
    message: str


class JobStatusResponse(BaseModel):
    """Response for job status queries.

    Attributes:
        job_id (UUID): Job identifier.
        status (JobStatus): Current status.
        document_id (UUID | None): Ingest's identifier of the document. None
            only for a job stored before identifiers were kept.
        trace_id (UUID | None): Identifier of the pipeline run, likewise.
        progress (AudioJobProgress | None): Progress information (if processing).
        result_url (str | None): URL to fetch results (if completed).
        error (str | None): Error message (if failed).
        error_code (str | None): Machine-readable failure code (if failed).
        attempt (int | None): How many times the job has been run.
        max_attempts (int | None): Most times it will be run.
        created_at (datetime): Job creation time.
        completed_at (datetime | None): Job completion time (if done).
    """

    job_id: UUID
    status: JobStatus
    document_id: UUID | None = None
    trace_id: UUID | None = None
    progress: AudioJobProgress | None = None
    result_url: str | None = None
    error: str | None = None
    error_code: str | None = None
    attempt: int | None = None
    max_attempts: int | None = None
    created_at: datetime
    completed_at: datetime | None = None


class JobTranscription(BaseModel):
    """What a finished job reports about its transcript.

    The transcript itself is in the job's output files, not in this summary.

    Attributes:
        model_config: Pydantic model configuration.
        provider (str): Speech-to-text vendor used.
        model (str): Vendor model used.
        language (str): Language code.
        word_count (int): Words transcribed.
        speaker_count (int): Speakers told apart (0 without diarization).
        duration_seconds (float): Length of the recording.
        duration_ms (int): The same length in milliseconds.
        confidence_mean (float | None): Average word confidence, if reported.
        cost_usd (Decimal | None): Cost of the vendor call, reported by the
            vendor or estimated from its price list.
        processing_time_seconds (float | None): Time the vendor took.
        vendor_requests (int): Requests this run sent to the vendor.
        reused_saved_response (bool): True when a saved vendor response was
            used, so nothing was sent.
    """

    model_config = ConfigDict(frozen=True)

    provider: str
    model: str
    language: str
    word_count: int
    speaker_count: int
    duration_seconds: float
    duration_ms: int
    confidence_mean: float | None = None
    cost_usd: Decimal | None = None
    processing_time_seconds: float | None = None
    vendor_requests: int
    reused_saved_response: bool


class JobCrossCheck(BaseModel):
    """What happened with the second vendor of a job that asked for one.

    What the two transcripts differ in is in the job's review.json.

    Attributes:
        model_config: Pydantic model configuration.
        provider (str): The second vendor.
        transcribed (bool): Whether its transcript was obtained.
        model (str | None): Its model.
        cost_usd (Decimal | None): Cost of its call.
        vendor_requests (int | None): Requests this run sent to it.
        reused_saved_response (bool | None): Whether a saved response was used.
        error_code (str | None): Why there is no transcript.
        error (str | None): The same in words, safe to show.
    """

    model_config = ConfigDict(frozen=True)

    provider: str
    transcribed: bool
    model: str | None = None
    cost_usd: Decimal | None = None
    vendor_requests: int | None = None
    reused_saved_response: bool | None = None
    error_code: str | None = None
    error: str | None = None


class JobResult(BaseModel):
    """Summary of a completed job, stored in the job record.

    Attributes:
        model_config: Pydantic model configuration.
        transcription (JobTranscription): Facts about the transcript.
        quality (AudioQualityMetrics): Measurements of the audio.
        artifacts (tuple[str, ...]): Names of the output files written.
        cross_check (JobCrossCheck | None): The second vendor's part; None
            unless the job asked for a cross-check.
    """

    model_config = ConfigDict(frozen=True)

    transcription: JobTranscription
    quality: AudioQualityMetrics
    artifacts: tuple[str, ...]
    cross_check: JobCrossCheck | None = None
