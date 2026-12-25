"""Fixtures for tests that run the real ffmpeg and ffprobe programs."""

from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from audio_processor.core.config import settings
from audio_processor.services.audio_converter import AudioConverter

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
