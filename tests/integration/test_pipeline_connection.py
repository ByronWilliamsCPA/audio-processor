"""The service as Ingest sees it: identifiers and callbacks, end to end.

Real uvicorn, redis-server, ARQ worker and FFmpeg. The vendors and the callback
receiver are localhost servers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from arq import create_pool
from arq.connections import RedisSettings
from pydantic import SecretStr

from audio_processor.core.config import settings
from audio_processor.core.job_files import upload_path
from audio_processor.core.job_store import RedisJobStore
from audio_processor.jobs.queue import deserialize_job, serialize_job
from tests.callback_receiver import SECRET, CallbackReceiver
from tests.integration.job_env import api_client, submit
from tests.integration.loop_guard import (
    event_loop_stays_free,  # noqa: F401
    heavy_imports,  # noqa: F401
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from tests.integration.job_env import JobEnv

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_TOKEN = "path-token-91c4"
_CONTRACT_KEYS = {
    "trace_id",
    "document_id",
    "state",
    "timestamp",
    "progress_pct",
    "error",
}


@pytest.fixture
def speech(make_media: Callable[..., Path]) -> Path:
    """A short audible recording."""
    return make_media(
        "meeting.m4a", "-f", "lavfi", "-i", "sine=frequency=220:duration=5"
    )


@pytest.fixture
def receiver(job_env: JobEnv, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Run a callback receiver and allow callbacks to it."""
    server = CallbackReceiver()
    for name, value in {
        "callback_allowed_hosts": server.host,
        "callback_secret": SecretStr(SECRET),
        "callback_allow_http": True,
        "public_base_url": "https://audio.example",
    }.items():
        monkeypatch.setattr(settings, name, value)
    yield server
    server.close()


def _url(receiver: CallbackReceiver) -> str:
    return f"{receiver.url}/api/v1/jobs/{_TOKEN}/status?key={_TOKEN}"


def _from_the_worker(receiver: CallbackReceiver) -> list[Any]:
    """Give the worker's callbacks, checking the API's ``queued`` one apart.

    The two processes send on their own, so ``queued`` may arrive after the
    worker's first callbacks (ADR-012).
    """
    queued = [call for call in receiver.calls if call.body["state"] == "queued"]
    assert [call.body["progress_pct"] for call in queued] == [0]
    return [call for call in receiver.calls if call.body["state"] != "queued"]


async def _stale_record(
    job_env: JobEnv, receiver: CallbackReceiver, status: str
) -> str:
    """Store a job that no worker has touched for a day and none will."""
    job_id = str(uuid.uuid4())
    old = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    redis = job_env.redis()
    try:
        await RedisJobStore(redis).create(
            job_id,
            {
                "id": job_id,
                "status": status,
                "input": {
                    "file_path": upload_path(job_env.temp, job_id, ".m4a").name,
                    "callback_url": _url(receiver),
                    "document_id": job_id,
                    "trace_id": job_id,
                    "provider": "deepgram",
                },
                "created_at": old,
            },
        )
    finally:
        await redis.aclose()
    return job_id


async def test_every_state_change_is_called_back_in_order(
    job_env: JobEnv,
    receiver: CallbackReceiver,
    speech: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    document, trace = str(uuid.uuid4()), str(uuid.uuid4())
    monkeypatch.setattr(settings, "log_level", "DEBUG")
    caplog.set_level(logging.DEBUG)

    async with api_client() as client:
        job_id = await submit(
            client,
            speech,
            document_id=document,
            trace_id=trace,
            callback_url=_url(receiver),
        )
        await job_env.run_worker()
        status = (await client.get(f"/api/v1/status/{job_id}")).json()
        results = (await client.get(f"/api/v1/results/{job_id}")).json()
        metadata = (
            await client.get(results["artifacts"]["transcript_metadata"])
        ).json()

    assert status["status"] == "completed", status
    from_worker = _from_the_worker(receiver)
    assert [call.body["state"] for call in from_worker] == [
        "conditioning",
        "transcribing",
        "assembling",
        "completed",
    ]
    assert [call.body["progress_pct"] for call in from_worker] == [10, 40, 80, 100]
    for call in receiver.calls:
        assert call.headers["x-callback-secret"] == SECRET
        assert (call.body["document_id"], call.body["trace_id"]) == (document, trace)
        assert call.body["error"] is None
        extra = {"output_uri"} if call.body["state"] == "completed" else set()
        assert set(call.body) == _CONTRACT_KEYS | extra
        datetime.fromisoformat(call.body["timestamp"])
    assert from_worker[-1].body["output_uri"] == (
        f"https://audio.example/api/v1/artifacts/{job_id}/TranscriptMetadata.json"
    )
    for answer in (status, results, metadata):
        assert (answer["document_id"], answer["trace_id"]) == (document, trace)

    printed = caplog.text + "".join(capfd.readouterr())
    assert "callback_sent" in printed
    assert SECRET not in printed
    assert _TOKEN not in printed
    assert _TOKEN not in json.dumps([status, results])
    assert SECRET not in json.dumps([status, results])


async def test_a_failed_job_is_called_back_with_the_contracts_code(
    job_env: JobEnv, receiver: CallbackReceiver, speech: Path
) -> None:
    job_env.vendor.statuses = [401]

    async with api_client() as client:
        job_id = await submit(client, speech, callback_url=_url(receiver))
        await job_env.run_worker()

    from_worker = _from_the_worker(receiver)
    last = from_worker[-1].body
    assert [call.body["state"] for call in from_worker] == [
        "conditioning",
        "transcribing",
        "failed",
    ]
    assert last["error"]["code"] == "DEEPGRAM_ERROR"
    assert last["error"]["details"] == {"service_code": "ASR_AUTH_ERROR"}
    assert last["error"]["message"] == (await job_env.record(job_id))["error"]
    assert "output_uri" not in last


@pytest.mark.parametrize("behaviour", ["silent", "failing", "unreachable"])
async def test_a_bad_receiver_changes_neither_the_job_nor_its_time(
    job_env: JobEnv,
    receiver: CallbackReceiver,
    speech: Path,
    monkeypatch: pytest.MonkeyPatch,
    behaviour: str,
) -> None:
    monkeypatch.setattr(settings, "callback_timeout_seconds", 3.0)
    monkeypatch.setattr(settings, "callback_max_attempts", 1)
    url = _url(receiver)
    if behaviour == "silent":
        receiver.release.clear()
    elif behaviour == "failing":
        receiver.statuses = [500] * 20
    else:
        receiver.close()

    async with api_client() as client:
        job_id = await submit(client, speech, callback_url=url)
        await job_env.run_worker()
        status = (await client.get(f"/api/v1/status/{job_id}")).json()

    record = await job_env.record(job_id)
    assert status["status"] == "completed", status
    took = datetime.fromisoformat(record["completed_at"]) - datetime.fromisoformat(
        record["started_at"]
    )
    # Four callbacks of this job, waited for in line, would take 12 seconds.
    assert took.total_seconds() < 3


async def test_a_job_the_api_finds_lost_is_called_back(
    job_env: JobEnv, receiver: CallbackReceiver
) -> None:
    job_id = await _stale_record(job_env, receiver, "transcribing")

    async with api_client() as client:
        first = (await client.get(f"/api/v1/status/{job_id}")).json()
        _ = await client.get(f"/api/v1/status/{job_id}")

    assert first["error_code"] == "OUTCOME_UNKNOWN"
    (call,) = receiver.calls
    assert call.body["state"] == "failed"
    assert call.body["error"]["code"] == "INTERNAL_ERROR"
    assert call.body["error"]["details"] == {"service_code": "OUTCOME_UNKNOWN"}


async def test_a_job_the_worker_finds_lost_is_called_back(
    job_env: JobEnv, receiver: CallbackReceiver
) -> None:
    job_id = await _stale_record(job_env, receiver, "preprocessing")
    upload_path(job_env.temp, job_id, ".m4a").write_bytes(b"left behind")
    # The worker tidies as it starts; burst mode needs something queued.
    pool = await create_pool(
        RedisSettings.from_dsn(job_env.redis_url),
        job_serializer=serialize_job,
        job_deserializer=deserialize_job,
    )
    try:
        _ = await pool.enqueue_job("process_audio_job", "no-such-job")
    finally:
        await pool.aclose()

    await job_env.run_worker()

    assert (await job_env.record(job_id))["status"] == "failed"
    assert receiver.states() == ["failed"]
    assert receiver.calls[0].body["error"]["code"] == "INTERNAL_ERROR"


async def test_a_job_the_api_cannot_queue_is_called_back(
    job_env: JobEnv,
    receiver: CallbackReceiver,
    speech: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Enqueueing without a queue connection is how a broken startup looks.
    monkeypatch.setattr(settings, "job_store_backend", "memory")

    async with api_client() as client:
        content = await asyncio.to_thread(speech.read_bytes)
        response = await client.post(
            "/api/v1/process",
            files={"file": (speech.name, content)},
            data={"callback_url": _url(receiver)},
        )

    assert response.status_code == 500
    assert receiver.states() == ["queued", "failed"]
    assert receiver.calls[-1].body["error"]["code"] == "INTERNAL_ERROR"


@pytest.mark.security
@pytest.mark.parametrize(
    ("changes", "url", "code"),
    [
        (
            {"callback_allowed_hosts": ""},
            "https://ingest.example/x",
            "CALLBACKS_DISABLED",
        ),
        ({}, "http://169.254.169.254/latest", "CALLBACK_URL_NOT_ALLOWED"),
        ({}, "http://127.0.0.1:1/x?key=path-token-91c4", "CALLBACK_URL_NOT_ALLOWED"),
    ],
)
async def test_a_url_that_is_not_allowed_is_refused_at_submission(
    job_env: JobEnv,
    receiver: CallbackReceiver,
    speech: Path,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, str],
    url: str,
    code: str,
) -> None:
    for name, value in changes.items():
        monkeypatch.setattr(settings, name, value)

    async with api_client() as client:
        content = await asyncio.to_thread(speech.read_bytes)
        response = await client.post(
            "/api/v1/process",
            files={"file": (speech.name, content)},
            data={"callback_url": url},
        )

    assert response.status_code == 422
    assert response.json()["error_code"] == code
    assert _TOKEN not in response.text
    assert receiver.calls == []
    redis = job_env.redis()
    try:
        assert await redis.keys("*") == []
    finally:
        await redis.aclose()
