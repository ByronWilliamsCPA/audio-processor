"""Declare a job lost when nothing can finish it any more (ADR-004).

A worker that is killed leaves its job unfinished. The queue runs it again,
but not if it has no attempts left or its queue entry is gone. The check runs
when someone asks about the job, and from the worker's housekeeping for the
jobs nobody asks about.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

import anyio.to_thread

from audio_processor.core.artifact_store import ArtifactStore
from audio_processor.core.config import settings
from audio_processor.core.exceptions import ErrorCode
from audio_processor.core.job_files import remove_job_files
from audio_processor.core.models import NON_TERMINAL_STATUSES, JobStatus
from audio_processor.jobs.deadline import JOB_TIMEOUT_GRACE_SECONDS
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from arq import ArqRedis

    from audio_processor.core.job_store import JobRecord, JobStore
    from audio_processor.services.callbacks import CallbackSender

logger = get_logger(__name__)

LOST_JOB_MESSAGE: Final = "job lost: no worker progress within the deadline window"


def _last_progress(record: JobRecord) -> datetime | None:
    """Find when a job was last written to.

    Args:
        record (JobRecord): The job record.

    Returns:
        datetime | None: The latest timestamp that can be read.
    """
    progress = record.get("progress")
    values = [record.get("created_at"), record.get("updated_at")]
    if isinstance(progress, dict):
        values.append(cast("dict[str, object]", progress).get("updated_at"))
    times: list[datetime] = []
    for value in values:
        if not isinstance(value, str):
            continue
        try:
            found = datetime.fromisoformat(value)
        except ValueError:
            continue
        times.append(found if found.tzinfo else found.replace(tzinfo=UTC))
    return max(times, default=None)


async def _still_queued(job_id: str, pool: ArqRedis) -> bool:
    """Say whether the queue still intends to run a job.

    Args:
        job_id (str): Job identifier.
        pool (ArqRedis): Queue connection.

    Returns:
        bool: True if it is waiting, deferred or running.
    """
    from arq.jobs import Job  # noqa: PLC0415
    from arq.jobs import JobStatus as QueueStatus  # noqa: PLC0415

    state = await Job(job_id, pool).status()
    return state not in {QueueStatus.not_found, QueueStatus.complete}


async def fail_if_lost(
    job_id: str,
    record: JobRecord,
    store: JobStore,
    pool: ArqRedis | None,
    callbacks: CallbackSender | None = None,
) -> JobRecord:
    """Mark an abandoned job failed.

    A job is lost when it is unfinished, nothing has written to it for longer
    than a job may run, and the queue no longer holds it.

    Args:
        job_id (str): Job identifier.
        record (JobRecord): Its record.
        store (JobStore): Job records.
        pool (ArqRedis | None): Queue connection, if the API has one.
        callbacks (CallbackSender | None): Tells the job's sender it failed.

    Returns:
        JobRecord: The record as it is now.
    """
    status = record.get("status")
    if status not in NON_TERMINAL_STATUSES:
        return record
    last = _last_progress(record)
    window = settings.job_timeout_seconds + JOB_TIMEOUT_GRACE_SECONDS
    if last is None or (datetime.now(UTC) - last).total_seconds() <= window:
        return record
    if pool is not None and await _still_queued(job_id, pool):
        return record

    # A call may have been made and billed if the job got as far as the vendor.
    code = (
        ErrorCode.OUTCOME_UNKNOWN
        if status == JobStatus.TRANSCRIBING.value
        else ErrorCode.INTERNAL_ERROR
    )
    # #CRITICAL: concurrency: the guard keeps a worker's result that arrives
    # between the read and this write.
    # #VERIFY: tests/unit/test_lost_jobs.py finishes the job in between.
    if await store.transition(
        job_id,
        from_statuses=NON_TERMINAL_STATUSES,
        to_status=JobStatus.FAILED.value,
        error=LOST_JOB_MESSAGE,
        error_code=code.value,
        completed_at=datetime.now(UTC).isoformat(),
    ):
        logger.warning("job_lost", job_id=job_id, error_code=code.value)
        values = record.get("input")
        job_input = (
            cast("dict[str, object]", values) if isinstance(values, dict) else {}
        )
        if callbacks is not None:
            callbacks.notify(
                job_id,
                job_input,
                JobStatus.FAILED,
                percent=100,
                error_code=code.value,
                message=LOST_JOB_MESSAGE,
            )
        upload = job_input.get("file_path")
        await anyio.to_thread.run_sync(
            remove_job_files,
            Path(settings.audio_temp_dir),
            job_id,
            upload if isinstance(upload, str) else None,
        )
        artifacts = ArtifactStore(Path(settings.artifact_dir))
        await anyio.to_thread.run_sync(artifacts.remove_partial_files, job_id)
    return await store.get(job_id) or record
