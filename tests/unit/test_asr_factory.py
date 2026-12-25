"""Tests for building providers from settings."""

from __future__ import annotations

import httpx
import pytest

from audio_processor.asr.base import ASRRequest
from audio_processor.asr.factory import create_provider
from audio_processor.core.config import Settings
from audio_processor.core.exceptions import (
    ErrorCode,
    TranscriptionError,
    ValidationError,
)
from tests.fixtures.asr import support

VARIABLES = {"deepgram": "DEEPGRAM_API_KEY", "elevenlabs": "ELEVENLABS_API_KEY"}


def settings(**values):
    values.setdefault("deepgram_api_key", "dg-test-value")
    values.setdefault("elevenlabs_api_key", "el-test-value")
    return Settings(**values)


def sent_by(tmp_path, config, name=None):
    """Build a provider and return the request it sends."""
    fake = support.Vendor(httpx.Response(200, content=b"{}"))
    provider = create_provider(config, name, client=fake.client())
    provider.transcribe(support.make_audio(tmp_path), ASRRequest())
    return provider, fake.requests[0]


def test_default_provider_follows_the_settings(tmp_path):
    provider, request = sent_by(tmp_path, settings())

    assert (provider.name, provider.model) == ("deepgram", "nova-3")
    assert request.url.host == "api.deepgram.com"
    assert request.headers["authorization"] == "Token dg-test-value"


def test_configured_provider(tmp_path):
    config = settings(
        asr_provider="elevenlabs",
        elevenlabs_model="scribe_v2",
        elevenlabs_base_url="https://api.eu.residency.elevenlabs.io",
    )

    provider, request = sent_by(tmp_path, config)

    assert (provider.name, provider.model) == ("elevenlabs", "scribe_v2")
    assert request.url.host == "api.eu.residency.elevenlabs.io"
    assert request.headers["xi-api-key"] == "el-test-value"


def test_named_provider_and_its_settings(tmp_path):
    config = settings(
        asr_provider="elevenlabs",
        deepgram_model="nova-3-medical",
        deepgram_base_url="https://api.eu.deepgram.com",
        deepgram_mip_opt_out=False,
    )

    provider, request = sent_by(tmp_path, config, " Deepgram ")

    assert provider.model == "nova-3-medical"
    assert request.url.host == "api.eu.deepgram.com"
    assert request.url.params["mip_opt_out"] == "false"


def test_read_timeout_follows_the_settings(tmp_path):
    _, request = sent_by(tmp_path, settings(asr_timeout_seconds=123.0))

    assert request.extensions["timeout"] == {
        "connect": 30.0,
        "read": 123.0,
        "write": 300.0,
        "pool": 30.0,
    }


def test_surrounding_whitespace_in_a_key_is_removed(tmp_path):
    _, request = sent_by(tmp_path, settings(deepgram_api_key="  dg-from-file\n"))

    assert request.headers["authorization"] == "Token dg-from-file"


@pytest.mark.parametrize("vendor", support.VENDORS)
@pytest.mark.parametrize(
    "key",
    [None, "", "   ", "your-key-here", "your_deepgram_api_key", "<key>", "changeme"],
)
def test_missing_key(vendor, key):
    config = settings(**{f"{vendor}_api_key": key})

    with pytest.raises(TranscriptionError) as error:
        create_provider(config, vendor)

    assert error.value.error_code == ErrorCode.ASR_NOT_CONFIGURED
    assert error.value.transient is False
    assert VARIABLES[vendor] in error.value.message


@pytest.mark.parametrize("key", ["two words", "line\nbreak", "cl\u00e9-secr\u00e8te"])
def test_key_that_cannot_be_sent(key):
    with pytest.raises(TranscriptionError) as error:
        create_provider(settings(deepgram_api_key=key))

    assert error.value.error_code == ErrorCode.ASR_NOT_CONFIGURED
    assert key not in error.value.message


def test_no_fallback_to_the_other_vendor():
    with pytest.raises(TranscriptionError):
        create_provider(settings(deepgram_api_key=None))


def test_unknown_provider():
    with pytest.raises(ValidationError) as error:
        create_provider(settings(), "whisper")

    assert error.value.details == {"field": "provider", "value": "whisper"}
