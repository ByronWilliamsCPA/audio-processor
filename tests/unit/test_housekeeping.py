"""The rounds a worker makes to clear what crashes left behind."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import TYPE_CHECKING, Any, cast

import pytest
from typing_extensions import override

from audio_processor.core.job_store import InMemoryJobStore
from audio_processor.jobs.housekeeping import keep_tidy

if TYPE_CHECKING:
    from pathlib import Path

    from arq import ArqRedis

pytestmark = pytest.mark.asyncio


class _AwayOnce(InMemoryJobStore):
    """A store whose first read fails, as when Redis is restarting."""

    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    @override
    async def get(self, job_id: str) -> dict[str, Any] | None:
        self.reads += 1
        if self.reads == 1:
            raise ConnectionError
        return await super().get(job_id)


async def test_a_failed_round_does_not_end_the_rounds(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = _AwayOnce()
    job_id = str(uuid.uuid4())
    await store.create(job_id, {"status": "completed"})
    upload = tmp_path / f"{job_id}.input.wav"
    upload.write_bytes(b"left behind")
    # A finished job needs nothing from the queue.
    pool = cast("ArqRedis", None)
    rounds = asyncio.create_task(
        keep_tidy(tmp_path, store, pool, interval_seconds=0.01)
    )

    try:
        async with asyncio.timeout(5):
            while upload.exists():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
    finally:
        rounds.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await rounds

    assert "housekeeping_failed" in caplog.text
