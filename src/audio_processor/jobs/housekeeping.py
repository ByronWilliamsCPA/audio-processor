"""Settle what a crash left behind: jobs nothing will finish, and their files.

A killed process leaves a record that says the job is running, or an upload no
record describes. Waiting for someone to ask about the job would keep both, and
the upload, for as long as nobody does. A worker therefore looks when it starts
and then every few minutes.

Only jobs that still have temporary files are looked at, so there is no scan of
the job store. An unfinished job without files is settled when it is read.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

import anyio.to_thread

from audio_processor.core.config import settings
from audio_processor.core.job_files import job_ids_with_files, sweep_orphans
from audio_processor.jobs.deadline import JOB_TIMEOUT_GRACE_SECONDS
from audio_processor.jobs.lost_jobs import fail_if_lost
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from pathlib import Path

    from arq import ArqRedis

    from audio_processor.core.job_store import JobStore
    from audio_processor.services.callbacks import CallbackSender

logger = get_logger(__name__)

INTERVAL_SECONDS: Final = 300.0


async def tidy(
    temp_dir: Path,
    store: JobStore,
    pool: ArqRedis,
    callbacks: CallbackSender | None = None,
) -> None:
    """Fail lost jobs, then delete the files no job will use again.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.
        store (JobStore): Job records.
        pool (ArqRedis): Queue connection.
        callbacks (CallbackSender | None): Tells senders their job was lost.
    """
    for job_id in await anyio.to_thread.run_sync(job_ids_with_files, temp_dir):
        record = await store.get(job_id)
        if record is not None:
            _ = await fail_if_lost(job_id, record, store, pool, callbacks)
    _ = await sweep_orphans(
        temp_dir,
        store,
        older_than_seconds=settings.job_timeout_seconds + JOB_TIMEOUT_GRACE_SECONDS,
    )


async def keep_tidy(
    temp_dir: Path,
    store: JobStore,
    pool: ArqRedis,
    *,
    interval_seconds: float,
    callbacks: CallbackSender | None = None,
) -> None:
    """Run ``tidy`` again and again until cancelled.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.
        store (JobStore): Job records.
        pool (ArqRedis): Queue connection.
        interval_seconds (float): Pause before each run.
        callbacks (CallbackSender | None): Tells senders their job was lost.
    """
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await tidy(temp_dir, store, pool, callbacks)
        # #ASSUME: external-resources: Redis or the disk can be away for a
        # while. One failed round must not end the rounds that follow.
        # #VERIFY: tests/unit/test_housekeeping.py fails a round.
        except Exception as exc:  # noqa: BLE001
            logger.warning("housekeeping_failed", error_type=type(exc).__name__)
