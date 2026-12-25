"""Values no vendor should send must not crash a parser.

Found by ``fuzz/fuzz_vendor_response.py``. The response is already paid for when
it is parsed, so a bad number is ignored like a missing one.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from audio_processor.asr.base import ASRRequest, RawTranscription
from audio_processor.asr.deepgram import DeepgramProvider
from audio_processor.asr.elevenlabs import ElevenLabsProvider

# A JSON integer that no float can hold. Python reads it as an exact int.
_HUGE = 10**400


def _raw(vendor: str, payload: object) -> RawTranscription:
    return RawTranscription(
        provider=vendor,
        model="model",
        body=json.dumps(payload).encode(),
        request_params={},
        audio_sha256="0" * 64,
        received_at=datetime(2026, 1, 1, tzinfo=UTC),
        elapsed_seconds=1.0,
    )


def test_deepgram_ignores_numbers_too_large_for_a_float() -> None:
    word = {"word": "hello", "start": _HUGE, "end": _HUGE, "confidence": _HUGE}
    payload = {
        "metadata": {"duration": _HUGE},
        "results": {
            "channels": [{"alternatives": [{"transcript": "hello", "words": [word]}]}]
        },
    }
    provider = DeepgramProvider(SecretStr("unused"))

    result = provider.parse(_raw("deepgram", payload), ASRRequest())

    assert result.metadata.duration_seconds == 0.0
    assert [(w.start, w.end, w.confidence) for w in result.words] == [(0.0, 0.0, None)]


def test_elevenlabs_ignores_numbers_too_large_for_a_float() -> None:
    word = {"type": "word", "text": "hello", "start": _HUGE, "logprob": -_HUGE}
    payload = {"text": "hello", "audio_duration_secs": _HUGE, "words": [word]}
    provider = ElevenLabsProvider(SecretStr("unused"))

    result = provider.parse(_raw("elevenlabs", payload), ASRRequest())

    assert result.metadata.duration_seconds == 0.0
    assert [(w.start, w.confidence) for w in result.words] == [(0.0, None)]


@pytest.mark.parametrize("digits", [10, 5000])
def test_elevenlabs_treats_an_absurd_speaker_number_as_unknown(digits: int) -> None:
    word = {"type": "word", "text": "hello", "start": 0, "end": 1}
    payload = {
        "text": "hello",
        "words": [word | {"speaker_id": "speaker_" + "9" * digits}],
    }
    provider = ElevenLabsProvider(SecretStr("unused"))

    result = provider.parse(_raw("elevenlabs", payload), ASRRequest())

    assert [w.speaker for w in result.words] == [None]
    assert result.speakers == ()
