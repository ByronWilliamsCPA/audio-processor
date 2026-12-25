"""What a client is told about a failure."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from audio_processor.core.config import settings
from audio_processor.core.exceptions import (
    AudioProcessorError,
    ErrorCode,
    JobTimeoutError,
    TranscriptionError,
    ValidationError,
)
from audio_processor.core.failures import describe_failure, public_message


@pytest.mark.parametrize(
    ("message", "hidden"),
    [
        ("cannot open /var/lib/audio/temp/abc.input.wav", "/var/lib"),
        ("No such file: '/home/app/.cache/x'", "/home/app"),
        ("output (/srv/data/y.flac) is missing", "/srv/data"),
    ],
)
def test_server_paths_are_removed(message: str, hidden: str) -> None:
    safe = public_message(message)

    assert hidden not in safe
    assert "[path]" in safe


@pytest.mark.parametrize(
    "message",
    [
        "Deepgram returned HTTP 502 from https://api.deepgram.com/v1/listen",
        "The sample rate is 16000 Hz / mono",
        "audio/wav is not supported",
    ],
)
def test_other_text_is_kept(message: str) -> None:
    assert public_message(message) == message


def test_configured_keys_are_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "deepgram_api_key", SecretStr("dg-123456789"))

    assert "dg-123456789" not in public_message("bad key dg-123456789")


@pytest.mark.parametrize(
    ("error", "stage", "code"),
    [
        (
            ValidationError("silent", error_code="QUALITY_TOO_LOW"),
            "x",
            "QUALITY_TOO_LOW",
        ),
        (ValidationError("plain"), "preparing", "INTERNAL_ERROR"),
        (AudioProcessorError("FFmpeg not found"), "preparing", "INTERNAL_ERROR"),
        (
            TranscriptionError("no key", error_code="ASR_NOT_CONFIGURED"),
            "preparing",
            "ASR_NOT_CONFIGURED",
        ),
        (JobTimeoutError(), "transcribing", "ASR_TIMEOUT"),
        (JobTimeoutError(), "preparing", "INTERNAL_ERROR"),
        (RuntimeError("secret detail"), "preparing", "INTERNAL_ERROR"),
    ],
)
def test_every_failure_gets_an_agreed_code(
    error: Exception, stage: str, code: str
) -> None:
    found, message = describe_failure(error, stage=stage)

    assert found is ErrorCode(code)
    assert message
    assert "secret detail" not in message
