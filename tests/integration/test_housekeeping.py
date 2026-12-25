"""Jobs nothing will finish are settled without anyone asking about them.

A worker killed on a job's last attempt, or a queue entry that was lost,
leaves a record that says the job is running, with its upload beside it.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from audio_processor.core.config import settings
from audio_processor.core.job_store import RedisJobStore
from tests.integration.job_env import api_client, submit
from tests.integration.test_worker_process import worker_process

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from tests.integration.job_env import JobEnv

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_OFTEN = """
from arq.cli import cli
from audio_processor.jobs import housekeeping
housekeeping.INTERVAL_SECONDS = 0.2
cli(['audio_processor.jobs.worker.WorkerSettings'])
"""


async def _uploaded(job_env: JobEnv, make_media: Callable[..., Path]) -> str:
    recording = await asyncio.to_thread(
        make_media, "meeting.wav", "-f", "lavfi", "-i", "sine=duration=4"
    )
    async with api_client() as client:
        return await submit(client, recording)


async def _abandon(job_env: JobEnv, job_id: str) -> None:
    """Leave the job as a worker that died on its last attempt leaves it."""
    long_ago = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    redis = job_env.redis()
    try:
        await redis.zrem("arq:queue", job_id)
        await redis.delete(f"arq:job:{job_id}")
        await RedisJobStore(redis).update(
            job_id, status="transcribing", created_at=long_ago, updated_at=long_ago
        )
    finally:
        await redis.aclose()


async def test_a_starting_worker_settles_an_abandoned_job(
    job_env: JobEnv, make_media: Callable[..., Path]
) -> None:
    job_id = await _uploaded(job_env, make_media)
    await _abandon(job_env, job_id)

    await job_env.run_worker()

    record = await job_env.record(job_id)
    assert record["status"] == "failed", record
    assert record["error_code"] == "OUTCOME_UNKNOWN"
    assert list(job_env.temp.iterdir()) == []
    assert job_env.vendor.requests == []


async def test_a_running_worker_settles_what_is_abandoned_later(
    job_env: JobEnv,
    make_media: Callable[..., Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = tmp_path / "worker.log"
    # The API writes the upload and the record, but the queue never has them.
    monkeypatch.setattr(settings, "enqueue_enabled", False)

    async with worker_process(job_env, log, _OFTEN) as worker:
        async with asyncio.timeout(60):
            while "worker_starting" not in log.read_text():
                assert worker.poll() is None, log.read_text()
                await asyncio.sleep(0.05)
        job_id = await _uploaded(job_env, make_media)
        await _abandon(job_env, job_id)
        # An upload cut off before its record was written.
        cut_off = job_env.temp / f"{uuid.uuid4()}.input.wav"
        cut_off.write_bytes(b"RIFF")
        os.utime(cut_off, (0, 0))

        async with asyncio.timeout(20):
            while list(job_env.temp.iterdir()):  # noqa: ASYNC110
                await asyncio.sleep(0.05)

    record = await job_env.record(job_id)
    assert record["status"] == "failed", log.read_text()
    assert job_env.vendor.requests == []
