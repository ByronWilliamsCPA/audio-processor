"""Run the real API and worker in the test's event loop."""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
import uvicorn
from arq.connections import RedisSettings
from arq.worker import create_worker
from redis.asyncio import Redis

from audio_processor.api import app
from audio_processor.core.config import settings
from audio_processor.core.job_store import RedisJobStore
from audio_processor.jobs.deadline import JOB_TIMEOUT_GRACE_SECONDS
from audio_processor.jobs.worker import WorkerSettings
from tests.conftest import require_service

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.fake_vendor import FakeVendor


def require_media_tools() -> None:
    """Skip, or fail in CI, without FFmpeg."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        require_service("ffmpeg and ffprobe are not installed")


@dataclass
class JobEnv:
    """The settings and services of one end-to-end test."""

    redis_url: str
    vendor: FakeVendor
    temp: Path
    artifacts: Path

    def redis(self) -> Redis:
        """Connect to the test's Redis; close the client after use."""
        return Redis.from_url(self.redis_url)

    async def record(self, job_id: str) -> dict[str, Any]:
        """Read a job record straight from Redis."""
        redis = self.redis()
        try:
            record = await RedisJobStore(redis).get(job_id)
        finally:
            await redis.aclose()
        assert record is not None
        return record

    async def run_worker(self) -> None:
        """Run a real worker until the queue is empty."""
        # The class reads the settings when imported; pass this test's values.
        worker = create_worker(
            WorkerSettings,
            redis_settings=RedisSettings.from_dsn(self.redis_url),
            max_jobs=settings.worker_max_jobs,
            job_timeout=settings.job_timeout_seconds + JOB_TIMEOUT_GRACE_SECONDS,
            max_tries=settings.job_max_retries,
            burst=True,
            poll_delay=0.05,
            handle_signals=False,
        )
        try:
            await worker.async_run()
        finally:
            await worker.close()


@contextlib.asynccontextmanager
async def serve_api() -> AsyncIterator[str]:
    """Serve the real application on a local port.

    Yields:
        str: Its base URL.
    """
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, lifespan="on")
    )
    task = asyncio.create_task(server.serve())
    try:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(20):
                while not (server.started or task.done()):  # noqa: ASYNC110
                    await asyncio.sleep(0.01)
        assert server.started
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task
        # The application object outlives the server; forget its connections.
        for name in ("job_store", "arq_pool"):
            if hasattr(app.state, name):
                delattr(app.state, name)


@contextlib.asynccontextmanager
async def api_client() -> AsyncIterator[httpx.AsyncClient]:
    """Serve the application and connect to it.

    Yields:
        httpx.AsyncClient: A client of the running server.
    """
    async with (
        serve_api() as url,
        httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client,
    ):
        yield client


async def submit(client: httpx.AsyncClient, path: Path, **data: Any) -> str:
    """Upload a file and return the job id."""
    content = await asyncio.to_thread(path.read_bytes)
    response = await client.post(
        "/api/v1/process", files={"file": (path.name, content)}, data=data
    )
    assert response.status_code == 202, response.text
    return response.json()["job_id"]
