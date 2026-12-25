"""Response bodies that only the API builds."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Required at runtime for Pydantic
from uuid import UUID  # noqa: TC003 - Required at runtime for Pydantic

from pydantic import BaseModel

from audio_processor.core.models import (  # noqa: TC001 - needed by Pydantic
    AudioQualityMetrics,
    JobCrossCheck,
    JobResult,
    JobStatus,
    JobTranscription,
)


class ErrorResponse(BaseModel):
    """Body of a failed request.

    Attributes:
        detail (str | list[dict[str, object]]): What is wrong.
        error_code (str): Machine-readable code.
    """

    detail: str | list[dict[str, object]]
    error_code: str


class ProcessingTimes(BaseModel):
    """When a job was submitted and finished.

    Attributes:
        created_at (datetime | None): Submission time.
        completed_at (datetime | None): Completion time.
    """

    created_at: datetime | None = None
    completed_at: datetime | None = None


class JobResultsResponse(BaseModel):
    """Results of a completed job.

    Attributes:
        job_id (str): Job identifier.
        status (JobStatus): Always ``completed``.
        document_id (UUID | None): Ingest's identifier of the document. None
            only for a job stored before identifiers were kept.
        trace_id (UUID | None): Identifier of the pipeline run, likewise.
        processing (ProcessingTimes): Submission and completion times.
        transcription (JobTranscription): Words, speakers, length and cost.
        quality (AudioQualityMetrics): Measurements of the audio.
        artifacts (dict[str, str]): Download URL of each output file.
        result (JobResult): The stored result of the job.
        cross_check (JobCrossCheck | None): What happened with the second
            vendor; None unless the job asked for a cross-check.
    """

    job_id: str
    status: JobStatus
    document_id: UUID | None = None
    trace_id: UUID | None = None
    processing: ProcessingTimes
    transcription: JobTranscription
    quality: AudioQualityMetrics
    artifacts: dict[str, str]
    result: JobResult
    cross_check: JobCrossCheck | None = None
