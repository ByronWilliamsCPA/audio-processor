"""Unit tests for the job store abstraction."""

from __future__ import annotations

import asyncio

import pytest

from audio_processor.core.exceptions import ConfigurationError, DatabaseError
from audio_processor.core.job_store import (
    InMemoryJobStore,
    RedisJobStore,
    job_key,
)
from audio_processor.core.models import NON_TERMINAL_STATUSES, TERMINAL_STATUSES
from tests.unit._fake_redis import FakeRedis


class TestInMemoryJobStore:
    """Tests for the in-memory job store."""

    @pytest.mark.asyncio
    async def test_create_and_get_roundtrip(self) -> None:
        """A created record should be retrievable by id."""
        store = InMemoryJobStore()
        await store.create("j1", {"status": "queued", "input": {"x": 1}})
        record = await store.get("j1")
        assert record is not None
        assert record["status"] == "queued"

    @pytest.mark.asyncio
    async def test_get_missing_returns_none(self) -> None:
        """Fetching an unknown job returns None."""
        store = InMemoryJobStore()
        assert await store.get("nope") is None

    @pytest.mark.asyncio
    async def test_update_merges_only_non_none_fields(self) -> None:
        """Update should merge provided fields and skip None values."""
        store = InMemoryJobStore()
        await store.create("j1", {"status": "queued", "error": None})
        await store.update("j1", status="completed", error=None, result={"ok": True})
        record = await store.get("j1")
        assert record is not None
        assert record["status"] == "completed"
        assert record["result"] == {"ok": True}
        # error was None on update -> left unchanged (still None from create)
        assert record["error"] is None

    @pytest.mark.asyncio
    async def test_update_creates_when_absent(self) -> None:
        """Updating an unknown job creates a record."""
        store = InMemoryJobStore()
        await store.update("new", status="failed")
        record = await store.get("new")
        assert record is not None
        assert record["status"] == "failed"

    def test_sync_mapping_interface(self) -> None:
        """The store supports synchronous injection/inspection for tests."""
        store = InMemoryJobStore()
        store["j1"] = {"status": "queued"}
        assert "j1" in store
        assert store["j1"]["status"] == "queued"
        store.clear()
        assert "j1" not in store

    @pytest.mark.asyncio
    async def test_injected_record_visible_to_async_get(self) -> None:
        """A synchronously injected record is visible via async get."""
        store = InMemoryJobStore()
        store["j1"] = {"status": "completed"}
        record = await store.get("j1")
        assert record is not None
        assert record["status"] == "completed"

    @pytest.mark.asyncio
    async def test_get_returns_a_copy(self) -> None:
        """Mutating a fetched record must not alter stored state.

        Matches RedisJobStore, which always returns a freshly decoded record,
        so tests on the in-memory backend cannot mask aliasing bugs.
        """
        store = InMemoryJobStore()
        await store.create("j1", {"status": "queued"})
        fetched = await store.get("j1")
        assert fetched is not None
        fetched["status"] = "tampered"
        again = await store.get("j1")
        assert again is not None
        assert again["status"] == "queued"

    @pytest.mark.asyncio
    async def test_get_returns_a_deep_copy(self) -> None:
        """Mutating a *nested* value of a fetched record must not leak.

        A shallow ``dict`` copy would leave nested dicts (progress/input/result)
        aliased to stored state; only a deep copy gives the same isolation as
        RedisJobStore, which decodes fresh nested objects per field.
        """
        store = InMemoryJobStore()
        await store.create("j1", {"status": "queued", "progress": {"pct": 0}})
        fetched = await store.get("j1")
        assert fetched is not None
        progress = fetched["progress"]
        assert isinstance(progress, dict)
        progress["pct"] = 99
        again = await store.get("j1")
        assert again is not None
        assert again["progress"] == {"pct": 0}

    @pytest.mark.asyncio
    async def test_update_isolates_incoming_nested_fields(self) -> None:
        """Mutating a nested object passed to update must not alter stored state.

        Matches RedisJobStore, which JSON-encodes incoming values on write.
        """
        store = InMemoryJobStore()
        await store.create("j1", {"status": "queued"})
        progress = {"pct": 10}
        await store.update("j1", progress=progress)
        progress["pct"] = 99
        again = await store.get("j1")
        assert again is not None
        assert again["progress"] == {"pct": 10}


class TestInMemoryTransition:
    """A job changes state only from the states the caller allows."""

    @pytest.mark.asyncio
    async def test_changes_an_allowed_state_and_stamps_it(self) -> None:
        store = InMemoryJobStore()
        await store.create("j1", {"status": "queued"})

        changed = await store.transition(
            "j1",
            from_statuses=NON_TERMINAL_STATUSES,
            to_status="preprocessing",
            attempt=1,
            error=None,
        )

        record = await store.get("j1")
        assert changed
        assert record is not None
        assert record["status"] == "preprocessing"
        assert record["attempt"] == 1
        assert record["updated_at"]
        assert "error" not in record

    @pytest.mark.asyncio
    @pytest.mark.parametrize("finished", sorted(TERMINAL_STATUSES))
    async def test_a_finished_job_never_changes(self, finished: str) -> None:
        store = InMemoryJobStore()
        await store.create("j1", {"status": finished})

        changed = await store.transition(
            "j1", from_statuses=NON_TERMINAL_STATUSES, to_status="preprocessing"
        )

        assert not changed
        assert await store.get("j1") == {"status": finished}

    @pytest.mark.asyncio
    async def test_a_missing_job_is_not_created(self) -> None:
        store = InMemoryJobStore()

        changed = await store.transition(
            "gone", from_statuses=NON_TERMINAL_STATUSES, to_status="failed"
        )

        assert not changed
        assert await store.get("gone") is None


class TestRedisJobStore:
    """Tests for the Redis-backed job store using a fake connection."""

    @pytest.mark.asyncio
    async def test_create_roundtrips_record_with_ttl(self) -> None:
        """Create should persist every field and apply the TTL."""
        redis = FakeRedis()
        store = RedisJobStore(redis, ttl_seconds=123)  # type: ignore[arg-type]
        await store.create("j1", {"status": "queued", "input": {"x": 1}})
        assert await store.get("j1") == {"status": "queued", "input": {"x": 1}}
        assert redis.last_ex == 123

    @pytest.mark.asyncio
    async def test_get_missing_returns_none(self) -> None:
        """An absent hash decodes to None, not an empty record."""
        redis = FakeRedis()
        store = RedisJobStore(redis)  # type: ignore[arg-type]
        assert await store.get("nope") is None

    @pytest.mark.asyncio
    async def test_get_decodes_bytes_and_str_fields(self) -> None:
        """Get should decode hash fields whether the client decodes or not."""
        redis = FakeRedis()
        store = RedisJobStore(redis)  # type: ignore[arg-type]
        await store.create("b", {"status": "a"})
        assert await store.get("b") == {"status": "a"}
        # A client created without decode_responses returns bytes field
        # names/values; the store must still decode them.
        redis_bytes = FakeRedis(decode_responses=False)
        store_bytes = RedisJobStore(redis_bytes)  # type: ignore[arg-type]
        await store_bytes.create("c", {"status": "z"})
        assert await store_bytes.get("c") == {"status": "z"}

    @pytest.mark.asyncio
    async def test_update_merges_existing_record(self) -> None:
        """Update should merge into the existing stored record."""
        redis = FakeRedis()
        store = RedisJobStore(redis)  # type: ignore[arg-type]
        await store.create("j1", {"status": "queued", "progress": None})
        await store.update("j1", status="transcribing", progress={"pct": 50})
        record = await store.get("j1")
        assert record is not None
        assert record.pop("updated_at")
        assert record == {"status": "transcribing", "progress": {"pct": 50}}

    @pytest.mark.asyncio
    async def test_update_on_missing_creates_record(self) -> None:
        """Update on an absent key starts from an empty record."""
        redis = FakeRedis()
        store = RedisJobStore(redis)  # type: ignore[arg-type]
        await store.update("missing", status="failed")
        record = await store.get("missing")
        assert record is not None
        assert record.pop("updated_at")
        assert record == {"status": "failed"}

    @pytest.mark.asyncio
    async def test_concurrent_field_updates_do_not_clobber(self) -> None:
        """Disjoint concurrent field updates must both survive (issue #54).

        A whole-record read-modify-write would lose one of these; per-field
        ``HSET`` keeps both.
        """
        redis = FakeRedis()
        store = RedisJobStore(redis)  # type: ignore[arg-type]
        await store.create("j1", {"status": "queued"})
        await asyncio.gather(
            store.update("j1", status="running"),
            store.update("j1", progress={"pct": 10}),
        )
        record = await store.get("j1")
        assert record is not None
        assert record.pop("updated_at")
        assert record == {"status": "running", "progress": {"pct": 10}}

    @pytest.mark.asyncio
    async def test_get_raises_on_corrupt_record(self) -> None:
        """A non-JSON field value surfaces as a typed DatabaseError, not a crash.

        Writing a raw (non-JSON-encoded) value mimics a corrupt or legacy
        record; the store must convert the JSONDecodeError into a logged
        DatabaseError rather than letting it propagate uncaught.
        """
        redis = FakeRedis()
        store = RedisJobStore(redis)  # type: ignore[arg-type]
        await redis.hset(job_key("bad"), mapping={"status": "not-json{"})
        with pytest.raises(DatabaseError, match="Corrupted job record"):
            await store.get("bad")

    @pytest.mark.asyncio
    async def test_non_positive_ttl_rejected(self) -> None:
        """A zero or negative TTL must raise rather than reach Redis EXPIRE.

        ``EXPIRE key 0`` (or negative) deletes the key immediately, so a job
        written with such a TTL would vanish; the store rejects it at
        construction so the misconfiguration surfaces loudly.
        """
        redis = FakeRedis()
        for bad_ttl in (0, -1):
            with pytest.raises(ConfigurationError, match="TTL must be positive"):
                RedisJobStore(redis, ttl_seconds=bad_ttl)  # type: ignore[arg-type]
