"""Fixtures for tests that run real programs: ffmpeg, ffprobe and redis-server."""

from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr
from redis import Redis

from audio_processor.core.config import settings
from audio_processor.services.audio_converter import AudioConverter
from tests.fake_vendor import KEY, FakeVendor
from tests.integration.job_env import JobEnv, require_media_tools

# Pytest reads these hooks from here and applies them to this folder only.
from tests.skip_guard import (
    pytest_make_collect_report,  # noqa: F401
    pytest_runtest_makereport,  # noqa: F401
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path


@pytest.fixture
def ffmpeg() -> Callable[..., bytes]:
    """Return a runner for the real ffmpeg.

    Returns:
        Callable[..., bytes]: ``run(*arguments)`` returning ffmpeg's stdout.
    """
    program = shutil.which("ffmpeg") or "ffmpeg"

    def run(*arguments: str) -> bytes:
        return subprocess.run(  # noqa: S603 - arguments are written in the tests
            [program, "-v", "error", "-nostdin", "-y", *arguments],
            check=True,
            capture_output=True,
        ).stdout

    return run


@pytest.fixture
def make_media(tmp_path: Path, ffmpeg: Callable[..., bytes]) -> Callable[..., Path]:
    """Return a function that generates a small media file with ffmpeg.

    Args:
        tmp_path (Path): Test directory.
        ffmpeg (Callable[..., bytes]): Runner for ffmpeg.

    Returns:
        Callable[..., Path]: ``make(name, *ffmpeg_arguments)`` returning the path.
    """
    media = tmp_path / "media"
    media.mkdir()

    def make(name: str, *arguments: str) -> Path:
        path = media / name
        ffmpeg(*arguments, str(path))
        return path

    return make


@pytest.fixture(autouse=True)
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Provide the service temp directory and fail if a test leaves files in it.

    Autouse, so that every test in this folder gets the leftover check without
    asking for it (tests/CLAUDE.md, resource invariants).

    Args:
        tmp_path (Path): Test directory.
        monkeypatch (pytest.MonkeyPatch): Used to point settings at it.

    Yields:
        Path: The empty temp directory.
    """
    directory = tmp_path / "work"
    directory.mkdir()
    monkeypatch.setattr(settings, "audio_temp_dir", str(directory))
    yield directory
    assert sorted(directory.iterdir()) == []


@pytest.fixture
def converter(work_dir: Path) -> AudioConverter:
    """Return a converter that writes into the watched temp directory.

    Args:
        work_dir (Path): Temp directory checked for leftovers.

    Returns:
        AudioConverter: The converter.
    """
    return AudioConverter(temp_dir=str(work_dir))


@pytest.fixture
def vendor() -> Iterator[FakeVendor]:
    """Run both vendor APIs on localhost.

    Yields:
        FakeVendor: The server.
    """
    server = FakeVendor()
    yield server
    server.close()


@pytest.fixture
def job_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    work_dir: Path,
    redis_server_url: str,
    vendor: FakeVendor,
) -> JobEnv:
    """Configure the API and the worker for one end-to-end test.

    Args:
        tmp_path (Path): Test directory.
        monkeypatch (pytest.MonkeyPatch): Sets the settings.
        work_dir (Path): Temp directory checked for leftovers.
        redis_server_url (str): A private, real Redis server.
        vendor (FakeVendor): The vendor APIs.

    Returns:
        JobEnv: What the test needs.
    """
    require_media_tools()
    redis = Redis.from_url(redis_server_url)
    redis.flushdb()
    redis.close()
    artifacts = tmp_path / "artifacts"
    for name, value in {
        # The store first: enqueueing is only valid with the Redis store.
        "job_store_backend": "redis",
        "enqueue_enabled": True,
        "redis_url": redis_server_url,
        "artifact_dir": str(artifacts),
        "auth_required": False,
        "asr_provider": "deepgram",
        "asr_keyterms": "",
        "deepgram_api_key": SecretStr(KEY),
        "deepgram_base_url": vendor.url,
        "elevenlabs_api_key": SecretStr(KEY),
        "elevenlabs_base_url": vendor.url,
    }.items():
        monkeypatch.setattr(settings, name, value)
    return JobEnv(redis_server_url, vendor, work_dir, artifacts)
