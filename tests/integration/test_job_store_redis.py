"""The Redis job store against a real redis-server."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from redis.asyncio import Redis

from audio_processor.core.job_store import RedisJobStore, job_key
from audio_processor.core.models import NON_TERMINAL_STATUSES

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def redis(redis_server_url: str) -> AsyncIterator[Redis]:
    """Connect to an empty private server.

    Args:
        redis_server_url (str): The private server.

    Yields:
        Redis: The connection.
    """
    client = Redis.from_url(redis_server_url)
    await client.flushdb()
    yield client
    await client.aclose()


@pytest.mark.asyncio
async def test_a_transition_writes_fields_and_keeps_the_expiry(redis: Redis) -> None:
    store = RedisJobStore(redis, ttl_seconds=600)
    await store.create("j1", {"status": "queued", "input": {"x": 1}})
    await redis.expire(job_key("j1"), 5)

    changed = await store.transition(
        "j1",
        from_statuses=NON_TERMINAL_STATUSES,
        to_status="preprocessing",
        attempt=1,
        progress={"stage": "preprocessing"},
        error=None,
    )

    record = await store.get("j1")
    assert changed
    assert record is not None
    assert record["status"] == "preprocessing"
    assert record["attempt"] == 1
    assert record["input"] == {"x": 1}
    assert record["updated_at"]
    assert "error" not in record
    assert 590 < await redis.ttl(job_key("j1")) <= 600


@pytest.mark.asyncio
async def test_a_refused_transition_writes_nothing(redis: Redis) -> None:
    store = RedisJobStore(redis)
    await store.create("done", {"status": "completed"})

    for job_id in ("done", "missing"):
        assert not await store.transition(
            job_id, from_statuses=NON_TERMINAL_STATUSES, to_status="failed"
        )

    assert await store.get("done") == {"status": "completed"}
    assert await store.get("missing") is None
    assert not await redis.exists(job_key("missing"))


@pytest.mark.asyncio
async def test_of_racing_writers_exactly_one_finishes_the_job(redis: Redis) -> None:
    store = RedisJobStore(redis)
    await store.create("j1", {"status": "transcribing"})

    outcomes = await asyncio.gather(
        *(
            store.transition(
                "j1",
                from_statuses=NON_TERMINAL_STATUSES,
                to_status=("completed", "failed")[number % 2],
                winner=number,
            )
            for number in range(20)
        )
    )

    record = await store.get("j1")
    assert outcomes.count(True) == 1
    assert record is not None
    assert record["winner"] == outcomes.index(True)
