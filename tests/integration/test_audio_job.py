"""The worker job run with the real converter and quality assessor.

Only the vendor client and the artifact generator stay patched out.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from audio_processor.core.exceptions import ConfigurationError, ValidationError
from audio_processor.jobs.audio_tasks import process_audio_job
from audio_processor.services.deepgram_client import DeepgramTranscriptionClient
from tests.unit._fake_redis import FakeRedis

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
        reason="ffmpeg and ffprobe are not installed",
    ),
]


@pytest.fixture
def vendor() -> Callable[..., object]:
    """Replace the vendor client class, keeping its real signature."""
    with patch(
        "audio_processor.services.deepgram_client.DeepgramTranscriptionClient",
        autospec=DeepgramTranscriptionClient,
        side_effect=ConfigurationError("no key"),
    ) as double:
        yield double


@pytest.mark.asyncio
@pytest.mark.usefixtures("work_dir")
async def test_silent_upload_fails_before_the_vendor(
    make_media: Callable[..., Path], vendor: Callable[..., object]
) -> None:
    source = make_media(
        "silent.mp3", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "3"
    )

    context = {"redis": FakeRedis()}
    job = process_audio_job(
        context,  # type: ignore[arg-type]
        "silent-job",
        {"input": {"file_path": str(source)}},
    )

    with pytest.raises(ValidationError, match="silent"):
        await job

    vendor.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.usefixtures("work_dir")
async def test_audible_upload_reports_quality_and_leaves_no_audio(
    make_media: Callable[..., Path], vendor: Callable[..., object]
) -> None:
    source = make_media("tone.m4a", "-f", "lavfi", "-i", "sine=duration=3")

    result = await process_audio_job(
        {"redis": FakeRedis()},  # type: ignore[arg-type]
        "tone-job",
        {"input": {"file_path": str(source)}},
    )

    assert result["status"] == "completed"
    assert result["quality"]["sample_rate"] == 16000  # type: ignore[index]
    assert result["quality"]["duration_seconds"] == pytest.approx(3.0, abs=0.1)  # type: ignore[index]
    vendor.assert_called_once()  # type: ignore[attr-defined]
