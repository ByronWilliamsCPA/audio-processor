"""Which temporary files are deleted, and which are left alone."""

from __future__ import annotations

import os
import time
import uuid
from typing import TYPE_CHECKING

import pytest

from audio_processor.core.job_files import (
    remove_job_files,
    sweep_orphans,
    upload_path,
    work_dir,
)
from audio_processor.core.job_store import InMemoryJobStore

if TYPE_CHECKING:
    from pathlib import Path


def _files(temp: Path, job_id: str) -> None:
    upload_path(temp, job_id, ".mp3").write_bytes(b"x")
    work_dir(temp, job_id).mkdir()
    (work_dir(temp, job_id) / "tmp.nut").write_bytes(b"x")


def _age(temp: Path, seconds: float) -> None:
    then = time.time() - seconds
    for path in temp.iterdir():
        os.utime(path, (then, then))


def test_removing_a_job_touches_nothing_else(tmp_path: Path) -> None:
    temp = tmp_path / "temp"
    temp.mkdir()
    mine, other = str(uuid.uuid4()), str(uuid.uuid4())
    _files(temp, mine)
    _files(temp, other)
    outside = tmp_path / "keep.wav"
    outside.write_bytes(b"x")

    # A record that names a file which is not the job's own.
    remove_job_files(temp, mine, str(outside))

    assert outside.exists()
    assert sorted(path.name for path in temp.iterdir()) == sorted(
        [f"{other}.input.mp3", f"{other}.work"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "age", "kept"),
    [
        ("completed", 0, False),
        ("failed", 0, False),
        ("queued", 10_000, True),
        ("transcribing", 10_000, True),
        (None, 10_000, False),
        (None, 0, True),  # An upload whose record is not written yet.
    ],
)
async def test_the_sweep(
    tmp_path: Path, status: str | None, age: float, kept: bool
) -> None:
    job_id = str(uuid.uuid4())
    store = InMemoryJobStore()
    if status is not None:
        await store.create(job_id, {"status": status})
    _files(tmp_path, job_id)
    unrelated = tmp_path / "notes.txt"
    unrelated.write_bytes(b"x")
    _age(tmp_path, age)

    removed = await sweep_orphans(tmp_path, store, older_than_seconds=3600)

    assert removed == (0 if kept else 2)
    assert upload_path(tmp_path, job_id, ".mp3").exists() is kept
    assert work_dir(tmp_path, job_id).exists() is kept
    assert unrelated.exists()


@pytest.mark.asyncio
async def test_the_sweep_of_a_missing_directory(tmp_path: Path) -> None:
    store = InMemoryJobStore()

    assert await sweep_orphans(tmp_path / "none", store, older_than_seconds=0) == 0
