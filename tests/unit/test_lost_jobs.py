"""When an unfinished job is declared lost."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from audio_processor.core.config import settings
from audio_processor.core.job_files import upload_path, work_dir
from audio_processor.core.job_store import InMemoryJobStore
from audio_processor.jobs.deadline import JOB_TIMEOUT_GRACE_SECONDS
from audio_processor.jobs.lost_jobs import LOST_JOB_MESSAGE, fail_if_lost

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.asyncio

_WINDOW = 100 + JOB_TIMEOUT_GRACE_SECONDS


@pytest.fixture(autouse=True)
def limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "job_timeout_seconds", 100)
    monkeypatch.setattr(settings, "audio_temp_dir", str(tmp_path))


def _names(directory: Path) -> list[str]:
    return [path.name for path in directory.iterdir()]


def _ago(seconds: float) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


async def _job(store: InMemoryJobStore, tmp_path: Path, status: str, age: float) -> str:
    job_id = str(uuid.uuid4())
    upload = upload_path(tmp_path, job_id, ".wav")
    upload.write_bytes(b"x")
    work_dir(tmp_path, job_id).mkdir()
    await store.create(
        job_id,
        {
            "status": status,
            "input": {"file_path": str(upload)},
            "created_at": _ago(10_000),
            "progress": {"updated_at": _ago(age)},
        },
    )
    return job_id


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("queued", "INTERNAL_ERROR"),
        ("preprocessing", "INTERNAL_ERROR"),
        ("transcribing", "OUTCOME_UNKNOWN"),
        ("postprocessing", "INTERNAL_ERROR"),
    ],
)
async def test_a_stale_job_fails_and_loses_its_files(
    tmp_path: Path, status: str, code: str
) -> None:
    store = InMemoryJobStore()
    job_id = await _job(store, tmp_path, status, _WINDOW + 5)

    record = await fail_if_lost(job_id, store[job_id], store, None)

    assert record["status"] == "failed"
    assert record["error"] == LOST_JOB_MESSAGE
    assert record["error_code"] == code
    assert record["completed_at"]
    assert _names(tmp_path) == []


@pytest.mark.parametrize(
    ("status", "age"),
    [("transcribing", _WINDOW - 30), ("completed", 10_000), ("failed", 10_000)],
)
async def test_a_live_or_finished_job_is_left_alone(
    tmp_path: Path, status: str, age: float
) -> None:
    store = InMemoryJobStore()
    job_id = await _job(store, tmp_path, status, age)
    before = await store.get(job_id)

    record = await fail_if_lost(job_id, store[job_id], store, None)

    assert record["status"] == status
    assert await store.get(job_id) == before
    assert len(_names(tmp_path)) == 2


async def test_a_job_finished_between_read_and_write_is_kept(
    tmp_path: Path,
) -> None:
    store = InMemoryJobStore()
    job_id = await _job(store, tmp_path, "postprocessing", 10_000)
    stale = await store.get(job_id)
    assert stale is not None
    await store.update(job_id, status="completed")

    record = await fail_if_lost(job_id, stale, store, None)

    assert record["status"] == "completed"
    assert "error" not in record


async def test_a_lost_job_leaves_no_half_written_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    monkeypatch.setattr(settings, "artifact_dir", str(artifacts))
    store = InMemoryJobStore()
    job_id = await _job(store, tmp_path, "postprocessing", _WINDOW + 5)
    (artifacts / job_id).mkdir(parents=True)
    half_written = artifacts / job_id / ".tmp-k1ll3d.part"
    half_written.write_text("Speaker 1: half a sen")

    _ = await fail_if_lost(job_id, store[job_id], store, None)

    assert not half_written.exists()
