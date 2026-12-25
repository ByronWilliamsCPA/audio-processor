"""Upload through the real API, process with a real worker, read it all back.

Real uvicorn, redis-server, ARQ worker and FFmpeg. Only the vendors are a
localhost server answering with recorded responses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from arq import create_pool
from arq.connections import RedisSettings
from redis.asyncio import Redis

from audio_processor.core.artifact_store import ARTIFACT_CONTENT_TYPES
from audio_processor.core.config import settings
from audio_processor.core.job_store import RedisJobStore
from audio_processor.jobs.queue import deserialize_job, enqueue_task, serialize_job
from tests.fake_vendor import KEY
from tests.integration.job_env import api_client, submit

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    import httpx
    from arq import ArqRedis

    from tests.integration.job_env import JobEnv

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

# Far above scheduling noise, far below the seconds a blocked loop would show.
_MAX_STALL_SECONDS = 0.75


class _SlowCallbacks(logging.Handler):
    """Collect what asyncio reports as having held the loop too long."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seen: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith("Executing ") and " took " in message:
            self.seen.append(message)


@pytest_asyncio.fixture(autouse=True)
async def event_loop_stays_free() -> AsyncIterator[None]:
    """Fail a test in which the API or the worker blocks the event loop.

    Autouse (tests/CLAUDE.md, resource invariants). asyncio's debug mode
    times every step the loop runs, so the server, the worker and the jobs
    are all covered.
    """
    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    loop.slow_callback_duration = _MAX_STALL_SECONDS
    handler = _SlowCallbacks()
    logger = logging.getLogger("asyncio")
    logger.addHandler(handler)
    yield
    logger.removeHandler(handler)
    assert handler.seen == []


@pytest.fixture(scope="module", autouse=True)
def heavy_imports() -> None:
    """Load the libraries a running worker already has loaded."""
    import docling_core.types.doc  # noqa: F401
    import soundfile  # noqa: F401


@pytest.fixture
def speech(make_media: Callable[..., Path]) -> Path:
    """A short audible recording."""
    return make_media(
        "meeting.m4a", "-f", "lavfi", "-i", "sine=frequency=220:duration=5"
    )


async def _status(client: httpx.AsyncClient, job_id: str) -> dict[str, object]:
    response = await client.get(f"/api/v1/status/{job_id}")
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("provider", ["deepgram", "elevenlabs"])
async def test_upload_to_every_artifact(
    job_env: JobEnv, speech: Path, provider: str
) -> None:
    async with api_client() as client:
        job_id = await submit(client, speech, provider=provider, keyterms="Hortense")
        assert (await _status(client, job_id))["status"] == "queued"

        await job_env.run_worker()

        status = await _status(client, job_id)
        assert status["status"] == "completed", status
        results = (await client.get(f"/api/v1/results/{job_id}")).json()
        downloads = {
            name: await client.get(url) for name, url in results["artifacts"].items()
        }

    transcription = results["transcription"]
    assert transcription["provider"] == provider
    assert transcription["word_count"] > 100
    assert transcription["speaker_count"] >= 2
    assert transcription["duration_ms"] > 60_000
    assert float(transcription["cost_usd"]) > 0
    assert results["quality"]["duration_seconds"] == pytest.approx(5.0, abs=0.1)
    assert results["quality"]["quality_level"]

    folder = job_env.artifacts / job_id
    files = {
        response.url.path.rsplit("/", 1)[-1]: response
        for response in downloads.values()
    }
    assert set(files) == {path.name for path in folder.iterdir() if path.is_file()}
    assert {"transcript.txt", "transcript.html", "docling_dom.json"} <= set(files)
    for name, response in files.items():
        assert response.status_code == 200
        assert response.headers["content-type"] == ARTIFACT_CONTENT_TYPES[name]
        assert response.content == (folder / name).read_bytes()
        assert response.content
        if name.endswith(".json"):
            json.loads(response.content)
    assert job_id in files["TranscriptMetadata.json"].text

    (request,) = job_env.vendor.requests
    assert KEY in (
        request.headers.get("authorization") or request.headers["xi-api-key"]
    )
    sent = request.body if provider == "elevenlabs" else str(request.query).encode()
    assert b"Hortense" in sent
    record = await job_env.record(job_id)
    assert len(json.dumps(record)) < 10_000
    assert record["result"]["artifacts"]
    # Neither where the upload was nor where the transcript is.
    assert str(job_env.temp) not in json.dumps(record)
    assert str(job_env.artifacts) not in json.dumps(record)
    assert list(job_env.temp.iterdir()) == []

    # The queue speaks JSON, and one job id cannot be queued twice.
    redis = Redis.from_url(job_env.redis_url)
    try:
        stored = json.loads(await redis.get(f"arq:result:{job_id}"))
        assert stored["r"] == {"job_id": job_id, "status": "completed"}
    finally:
        await redis.aclose()


async def test_a_job_id_cannot_be_queued_twice(job_env: JobEnv) -> None:
    pool: ArqRedis = await create_pool(RedisSettings.from_dsn(job_env.redis_url))
    try:
        await enqueue_task(pool, "process_audio_job", "same", _job_id="same")
        with pytest.raises(RuntimeError, match="Failed to enqueue"):
            await enqueue_task(pool, "process_audio_job", "same", _job_id="same")
    finally:
        await pool.aclose()


async def test_four_jobs_finish_while_health_answers(
    job_env: JobEnv, make_media: Callable[..., Path]
) -> None:
    # Long enough that converting and measuring take real time.
    long = await asyncio.to_thread(
        make_media, "long.mp3", "-f", "lavfi", "-i", "sine=duration=600"
    )
    loop = asyncio.get_running_loop()
    latencies: list[float] = []

    async with api_client() as client:
        jobs = [await submit(client, long) for _ in range(4)]
        worker = asyncio.create_task(job_env.run_worker())
        while not worker.done():
            started = loop.time()
            response = await client.get("/health")
            latencies.append(loop.time() - started)
            assert response.status_code == 200
            await asyncio.sleep(0.05)
        await worker
        statuses = [(await _status(client, job))["status"] for job in jobs]

    assert statuses == ["completed"] * 4
    assert len(job_env.vendor.requests) == 4
    assert len(latencies) > 10
    assert max(latencies) < _MAX_STALL_SECONDS
    assert list(job_env.temp.iterdir()) == []


@pytest.mark.parametrize(
    ("budget", "code"),
    [(3, "ASR_TIMEOUT"), (0.05, "INTERNAL_ERROR")],
    ids=["waiting-for-the-vendor", "converting"],
)
async def test_a_job_that_runs_out_of_time_ends_failed(
    job_env: JobEnv,
    speech: Path,
    monkeypatch: pytest.MonkeyPatch,
    budget: float,
    code: str,
) -> None:
    job_env.vendor.release.clear()
    async with api_client() as client:
        job_id = await submit(client, speech)
        monkeypatch.setattr(settings, "job_timeout_seconds", budget)

        await job_env.run_worker()

        status = await _status(client, job_id)
        results = await client.get(f"/api/v1/results/{job_id}")

    assert status["status"] == "failed", status
    assert status["error_code"] == code
    assert results.status_code == 400
    assert results.json()["error_code"] == code
    assert list(job_env.temp.iterdir()) == []


async def test_failures_reach_the_client_with_a_code_and_no_secrets(
    job_env: JobEnv,
    speech: Path,
    make_media: Callable[..., Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    silent = await asyncio.to_thread(
        make_media,
        "silent.mp3",
        *("-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "3"),
    )
    corrupt = tmp_path / "corrupt.mp3"
    corrupt.write_bytes(b"this is not audio" * 100)

    async with api_client() as client:
        refused = await client.post(
            "/api/v1/process", files={"file": (corrupt.name, corrupt.read_bytes())}
        )
        quiet = await submit(client, silent)
        await job_env.run_worker()
        monkeypatch.setattr(settings, "deepgram_api_key", None)
        keyless = await submit(client, speech)
        await job_env.run_worker()
        bodies = [refused.text] + [
            (await client.get(f"/api/v1/status/{job}")).text for job in (quiet, keyless)
        ]

    assert refused.status_code == 400
    assert refused.json()["error_code"] == "INVALID_FILE_TYPE"
    assert (await job_env.record(quiet))["error_code"] == "QUALITY_TOO_LOW"
    assert (await job_env.record(keyless))["error_code"] == "ASR_NOT_CONFIGURED"
    assert job_env.vendor.requests == []
    for body in bodies:
        assert str(tmp_path) not in body
    assert list(job_env.temp.iterdir()) == []


async def test_no_data_path_reaches_the_log(
    job_env: JobEnv,
    speech: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(settings, "log_level", "DEBUG")
    caplog.set_level(logging.DEBUG)

    async with api_client() as client:
        # FFmpeg names the file it could not read in what it prints.
        refused = await client.post(
            "/api/v1/process", files={"file": ("bad.mp3", b"not audio" * 100)}
        )
        _ = await submit(client, speech)
        await job_env.run_worker()

    printed = caplog.text + "".join(capfd.readouterr())
    assert refused.status_code == 400
    assert "media_tool_failed" in printed
    assert "job_completed" in printed
    assert str(job_env.temp) not in printed
    assert str(job_env.artifacts) not in printed


async def test_an_unreachable_vendor_prints_no_key(
    job_env: JobEnv,
    speech: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        unreachable = f"http://127.0.0.1:{closed.getsockname()[1]}"
    for name, value in {
        "deepgram_base_url": unreachable,
        "asr_max_attempts": 2,
        "job_max_retries": 1,
        "log_level": "DEBUG",
    }.items():
        monkeypatch.setattr(settings, name, value)

    async with api_client() as client:
        job_id = await submit(client, speech)
        await job_env.run_worker()
        status = await _status(client, job_id)

    printed = caplog.text + "".join(capfd.readouterr())
    assert status["status"] == "failed", status
    assert status["error_code"] == "ASR_ERROR"
    # The failure was logged, naming the job even from modules that do not know
    # it, and the key is nowhere in it.
    lines = [record.getMessage() for record in caplog.records]
    assert any("asr_call_retrying" in line and job_id in line for line in lines)
    assert "job_failed" in printed
    assert KEY not in printed
    assert KEY not in json.dumps(status)


async def test_only_a_job_the_queue_has_forgotten_is_declared_lost(
    job_env: JobEnv,
) -> None:
    """A long wait in a busy queue must not look like a lost job."""
    waiting, forgotten = str(uuid.uuid4()), str(uuid.uuid4())
    old = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    pool = await create_pool(
        RedisSettings.from_dsn(job_env.redis_url),
        job_serializer=serialize_job,
        job_deserializer=deserialize_job,
    )
    try:
        store = RedisJobStore(pool)
        for job_id in (waiting, forgotten):
            await store.create(job_id, {"status": "queued", "created_at": old})
        await enqueue_task(pool, "process_audio_job", waiting, _job_id=waiting)

        async with api_client() as client:
            assert (await _status(client, waiting))["status"] == "queued"
            lost = await _status(client, forgotten)
    finally:
        await pool.aclose()

    assert lost["status"] == "failed"
    assert lost["error_code"] == "INTERNAL_ERROR"
    assert str(lost["error"]).startswith("job lost")
