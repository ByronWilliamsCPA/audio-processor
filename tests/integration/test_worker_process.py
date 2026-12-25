"""Stop a real worker process while the vendor is working on a paid request.

The worker is the one deployments run, started as its own process and sent the
signals an orchestrator sends.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.fake_vendor import KEY
from tests.integration.job_env import api_client, submit

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from tests.integration.job_env import JobEnv

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_ROOT = Path(__file__).resolve().parents[2]
_WORKER = "audio_processor.jobs.worker.WorkerSettings"
_AS_DEPLOYED = f"from arq.cli import cli; cli(['{_WORKER}'])"
# The same worker, but its wait for running jobs runs out after one second.
_IMPATIENT = f"""
from arq.cli import cli
from audio_processor.jobs.worker import WorkerSettings
WorkerSettings.job_completion_wait = 1
cli(['{_WORKER}'])
"""


@contextlib.asynccontextmanager
async def worker_process(
    job_env: JobEnv, log: Path, code: str = _AS_DEPLOYED
) -> AsyncIterator[subprocess.Popen[bytes]]:
    """Run a worker process configured like the test, and always reap it."""
    env = os.environ | {
        "PYTHONPATH": str(_ROOT / "src"),
        "REDIS_URL": job_env.redis_url,
        "JOB_STORE_BACKEND": "redis",
        "ENQUEUE_ENABLED": "true",
        "AUDIO_TEMP_DIR": str(job_env.temp),
        "ARTIFACT_DIR": str(job_env.artifacts),
        "ASR_PROVIDER": "deepgram",
        "DEEPGRAM_API_KEY": KEY,
        "DEEPGRAM_BASE_URL": job_env.vendor.url,
        "LOG_LEVEL": "DEBUG",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    with log.open("ab") as output:
        process = subprocess.Popen(  # noqa: S603, ASYNC220 - fixed arguments
            [sys.executable, "-c", code],
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            _ = await asyncio.to_thread(process.wait, 30)


async def _paid_request_started(
    job_env: JobEnv, process: subprocess.Popen[bytes]
) -> None:
    async with asyncio.timeout(60):
        while not job_env.vendor.received.is_set():
            assert process.poll() is None, "the worker exited early"
            await asyncio.sleep(0.05)


async def _exit_code(process: subprocess.Popen[bytes]) -> int:
    return await asyncio.to_thread(process.wait, 60)


async def _queued_job(job_env: JobEnv, make_media: Callable[..., Path]) -> str:
    recording = await asyncio.to_thread(
        make_media, "meeting.wav", "-f", "lavfi", "-i", "sine=duration=4"
    )
    job_env.vendor.release.clear()
    async with api_client() as client:
        return await submit(client, recording)


async def test_a_stopped_worker_finishes_the_paid_job(
    job_env: JobEnv, make_media: Callable[..., Path], tmp_path: Path
) -> None:
    job_id = await _queued_job(job_env, make_media)
    log = tmp_path / "worker.log"

    async with worker_process(job_env, log) as worker:
        await _paid_request_started(job_env, worker)
        worker.send_signal(signal.SIGTERM)
        await asyncio.sleep(1)
        assert worker.poll() is None, "did not wait for the running job"
        job_env.vendor.release.set()
        _ = await _exit_code(worker)

    record = await job_env.record(job_id)
    assert record["status"] == "completed", log.read_text()
    assert len(job_env.vendor.requests) == 1
    assert list(job_env.temp.iterdir()) == []
    assert KEY not in log.read_text()


async def test_a_job_cut_off_by_a_stop_is_not_paid_for_again(
    job_env: JobEnv, make_media: Callable[..., Path], tmp_path: Path
) -> None:
    job_id = await _queued_job(job_env, make_media)
    log = tmp_path / "worker.log"

    async with worker_process(job_env, log, _IMPATIENT) as worker:
        await _paid_request_started(job_env, worker)
        worker.send_signal(signal.SIGTERM)
        await asyncio.sleep(2)  # Past the wait: the job is now cancelled.
        job_env.vendor.release.set()
        _ = await _exit_code(worker)

    # Unfinished, at the stage it had reached; arq has it queued again.
    assert (await job_env.record(job_id))["status"] == "transcribing", log.read_text()
    # The call's thread outlived the job and saved what was paid for.
    assert list((job_env.artifacts / job_id / "raw").glob("deepgram.*.response.json"))

    await job_env.run_worker()

    record = await job_env.record(job_id)
    assert record["status"] == "completed", record
    assert record["attempt"] == 2
    assert record["result"]["transcription"]["reused_saved_response"] is True
    assert len(job_env.vendor.requests) == 1
    assert list(job_env.temp.iterdir()) == []


async def test_a_killed_worker_never_causes_a_second_charge(
    job_env: JobEnv, make_media: Callable[..., Path], tmp_path: Path
) -> None:
    job_id = await _queued_job(job_env, make_media)
    log = tmp_path / "worker.log"

    async with worker_process(job_env, log) as worker:
        await _paid_request_started(job_env, worker)
        worker.send_signal(signal.SIGKILL)
        _ = await _exit_code(worker)
    job_env.vendor.release.set()

    # arq holds a dead worker's job until this key expires.
    redis = job_env.redis()
    try:
        assert await redis.delete(f"arq:in-progress:{job_id}") == 1
    finally:
        await redis.aclose()

    await job_env.run_worker()

    record = await job_env.record(job_id)
    assert record["status"] == "failed", record
    assert record["error_code"] == "OUTCOME_UNKNOWN"
    assert len(job_env.vendor.requests) == 1
    assert list(job_env.temp.iterdir()) == []
