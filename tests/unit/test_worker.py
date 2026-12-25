"""The ARQ worker's configuration and lifecycle."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import uuid
from typing import TYPE_CHECKING
from unittest.mock import create_autospec

import pytest
from arq import ArqRedis
from arq.jobs import Job
from arq.worker import Worker

from audio_processor.core.config import settings
from audio_processor.core.job_store import RedisJobStore
from audio_processor.jobs.audio_tasks import process_audio_job
from audio_processor.jobs.queue import deserialize_job, serialize_job
from audio_processor.jobs.worker import (
    WorkerSettings,
    enqueue_task,
    shutdown,
    startup,
)
from tests.unit._fake_redis import FakeRedis

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_startup_prepares_the_context_and_removes_orphans(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(settings, "audio_temp_dir", str(tmp_path))
    monkeypatch.setattr(settings, "worker_max_jobs", 3)
    orphan = tmp_path / f"{uuid.uuid4()}.input.wav"
    orphan.write_bytes(b"left by a crash")
    os.utime(orphan, (0, 0))
    context: dict[str, object] = {"redis": FakeRedis()}

    await startup(context)

    assert isinstance(context["job_store"], RedisJobStore)
    assert context["stage_limiter"].total_tokens == 3  # type: ignore[attr-defined]
    assert not orphan.exists()
    assert "worker_starting" in caplog.text
    assert logging.getLogger("arq").handlers == []
    repeating = context["housekeeping"]
    assert isinstance(repeating, asyncio.Task)
    assert not repeating.done()

    await shutdown(context)

    assert repeating.cancelled()


@pytest.mark.asyncio
async def test_shutdown_logs(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        await shutdown({})

    assert "worker_stopping" in caplog.text


@pytest.mark.asyncio
async def test_enqueue_passes_arguments_and_the_job_id() -> None:
    redis = create_autospec(ArqRedis, instance=True)
    redis.enqueue_job.return_value = Job("job-abc", redis)

    queued = await enqueue_task(
        redis, "process_audio_job", "job-abc", _job_id="job-abc"
    )

    assert queued == "job-abc"
    redis.enqueue_job.assert_called_once_with(
        "process_audio_job", "job-abc", _job_id="job-abc"
    )


@pytest.mark.asyncio
async def test_enqueue_raises_when_the_queue_refuses() -> None:
    redis = create_autospec(ArqRedis, instance=True)
    redis.enqueue_job.return_value = None

    with pytest.raises(RuntimeError, match="Failed to enqueue task"):
        await enqueue_task(redis, "process_audio_job", "job-1")


def test_every_setting_is_one_arq_reads() -> None:
    """arq ignores an attribute it does not know, so a typo would be silent."""
    names = {name for name in vars(WorkerSettings) if not name.startswith("_")}

    assert names <= set(inspect.signature(Worker).parameters)
    assert process_audio_job in WorkerSettings.functions
    # The job records its own timeout before the queue's limit cancels it, and
    # running jobs are waited for when the worker stops.
    assert WorkerSettings.job_timeout > settings.job_timeout_seconds
    assert WorkerSettings.job_completion_wait >= settings.job_timeout_seconds


def test_jobs_and_failures_travel_as_json() -> None:
    encoded = serialize_job({"a": ("job-1",), "r": ValueError("boom")})

    assert isinstance(encoded, bytes)
    assert deserialize_job(encoded) == {"a": ["job-1"], "r": "boom"}
