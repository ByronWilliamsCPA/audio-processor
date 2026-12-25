"""ARQ worker configuration.

Start a worker with::

    arq audio_processor.jobs.worker.WorkerSettings

Stopping it (SIGTERM) stops new jobs and lets running ones finish for up to
``job_timeout_seconds``. The process manager's stop period must be at least as
long, or a job is killed during its vendor call and ends as OUTCOME_UNKNOWN.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, cast

import anyio
from arq.connections import RedisSettings

from audio_processor.core.config import settings
from audio_processor.core.job_store import RedisJobStore
from audio_processor.jobs import housekeeping
from audio_processor.jobs.audio_tasks import process_audio_job
from audio_processor.jobs.deadline import JOB_TIMEOUT_GRACE_SECONDS
from audio_processor.jobs.queue import deserialize_job, enqueue_task, serialize_job
from audio_processor.services.callbacks import CallbackSender
from audio_processor.utils.logging import get_logger, setup_logging

if TYPE_CHECKING:
    from arq import ArqRedis
    from redis.asyncio import Redis

logger = get_logger(__name__)

__all__ = ["WorkerSettings", "enqueue_task", "shutdown", "startup"]


async def startup(ctx: dict[str, object]) -> None:
    """Prepare a worker process before it takes jobs.

    Args:
        ctx (dict[str, object]): Context shared with every job.
    """
    setup_logging(
        level=settings.log_level,
        json_logs=settings.json_logs,
        include_timestamp=settings.include_timestamp,
    )
    # The arq command adds its own handler; the root handler is enough.
    logging.getLogger("arq").handlers.clear()

    store = RedisJobStore(cast("Redis", ctx["redis"]))
    ctx["job_store"] = store
    ctx["stage_limiter"] = anyio.CapacityLimiter(settings.worker_max_jobs)
    callbacks = CallbackSender()
    ctx["callbacks"] = callbacks
    # A crash leaves jobs and files behind that no job will ever settle.
    temp_dir = Path(settings.audio_temp_dir)
    pool = cast("ArqRedis", ctx["redis"])
    await housekeeping.tidy(temp_dir, store, pool, callbacks)
    ctx["housekeeping"] = asyncio.create_task(
        housekeeping.keep_tidy(
            temp_dir,
            store,
            pool,
            interval_seconds=housekeeping.INTERVAL_SECONDS,
            callbacks=callbacks,
        )
    )
    logger.info("worker_starting", max_jobs=settings.worker_max_jobs)


async def shutdown(ctx: dict[str, object]) -> None:
    """Stop the housekeeping of an ending worker and send what is queued.

    Args:
        ctx (dict[str, object]): Context shared with every job.
    """
    task = cast("asyncio.Task[None] | None", ctx.pop("housekeeping", None))
    if task is not None:
        _ = task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    callbacks = cast("CallbackSender | None", ctx.pop("callbacks", None))
    if callbacks is not None:
        await callbacks.drain()
    logger.info("worker_stopping")


class WorkerSettings:
    """Configuration the ``arq`` command reads.

    Attributes:
        functions (ClassVar[list[object]]): Jobs the worker runs.
        redis_settings: Where the queue is.
        max_jobs: Jobs run at the same time.
        job_timeout: When arq cancels a job. Longer than the job's own budget,
            so the job records its failure first.
        job_completion_wait: How long running jobs get after SIGTERM, so a
            paid call is not thrown away.
        keep_result: How long arq keeps a job's result.
        max_tries: Most times one job is run.
        retry_jobs: Whether an interrupted job is run again.
        job_serializer: How jobs are encoded.
        job_deserializer: How jobs are decoded.
        on_startup: Run before the first job.
        on_shutdown: Run after the last.
        health_check_interval: Seconds between health records.
    """

    functions: ClassVar[list[object]] = [process_audio_job]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = settings.worker_max_jobs
    job_timeout = settings.job_timeout_seconds + JOB_TIMEOUT_GRACE_SECONDS
    # #CRITICAL: payment: without this, arq cancels running jobs at SIGTERM,
    # in the middle of calls that are already billed.
    # #VERIFY: tests/integration/test_worker_process.py stops a worker during a
    # vendor call and counts one request.
    job_completion_wait = math.ceil(settings.job_timeout_seconds)
    keep_result = settings.job_result_ttl_seconds
    max_tries = settings.job_max_retries
    retry_jobs = True
    job_serializer = serialize_job
    job_deserializer = deserialize_job
    on_startup = startup
    on_shutdown = shutdown
    health_check_interval = 60
