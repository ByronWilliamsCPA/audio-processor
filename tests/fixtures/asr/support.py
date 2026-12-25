"""Shared helpers for the speech-to-text tests.

The JSON files next to this module are real vendor responses to a synthetic
one-minute meeting (three voices, scripted), with identifiers removed.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import SecretStr

from audio_processor.asr.base import RawTranscription
from audio_processor.asr.deepgram import DeepgramProvider
from audio_processor.asr.elevenlabs import ElevenLabsProvider
from audio_processor.core.models import PreparedAudio

if TYPE_CHECKING:
    from collections.abc import Callable

FIXTURES = Path(__file__).parent
SENTINEL_KEY = "sentinel-key-4f1d9c2b7a"  # pragma: allowlist secret
VENDORS = ("deepgram", "elevenlabs")
RESPONSES = {
    "deepgram": "deepgram_nova3.json",
    "elevenlabs": "elevenlabs_scribe_v3.json",
}


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str) -> dict[str, Any]:
    return json.loads(fixture_bytes(name))


def make_audio(directory: Path, *, content: bytes | None = None) -> PreparedAudio:
    """Write a small file standing in for the prepared FLAC."""
    data = content or b"fLaC" + bytes(range(256)) * 600
    path = directory / "prepared.flac"
    path.write_bytes(data)
    return PreparedAudio(
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        duration_seconds=62.18,
        sample_rate=16000,
        channels=1,
        size_bytes=len(data),
    )


class Vendor:
    """A vendor behind ``httpx.MockTransport`` that records every request.

    Each answer is a response, an httpx exception class to raise, or a function
    of the request. They are used in order; the last one repeats.
    """

    def __init__(self, *answers: httpx.Response | type[Exception] | Callable) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        answer = self.answers[min(len(self.requests), len(self.answers)) - 1]
        if isinstance(answer, httpx.Response):
            return httpx.Response(
                answer.status_code, headers=answer.headers, content=answer.content
            )
        if isinstance(answer, type):
            if issubclass(answer, httpx.RequestError):
                raise answer("simulated failure", request=request)
            raise answer("simulated failure")
        return answer(request)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def ok(name: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(200, headers=headers, content=fixture_bytes(name))


def vendor_ok(vendor: str) -> httpx.Response:
    headers = (
        fixture_json("elevenlabs_scribe_v3.headers.json")
        if vendor == "elevenlabs"
        else None
    )
    return ok(RESPONSES[vendor], headers)


def make_provider(
    vendor: str, fake: Vendor | None = None, **options: Any
) -> DeepgramProvider | ElevenLabsProvider:
    cls = DeepgramProvider if vendor == "deepgram" else ElevenLabsProvider
    client = options.pop("client", None) or (fake.client() if fake else None)
    return cls(SecretStr(SENTINEL_KEY), client=client, **options)


def raw_response(vendor: str, body: bytes) -> RawTranscription:
    return RawTranscription(
        provider=vendor,
        model="nova-3" if vendor == "deepgram" else "scribe_v3",
        body=body,
        request_params={},
        audio_sha256="0" * 64,
        received_at=datetime(2026, 12, 25, tzinfo=UTC),
        elapsed_seconds=1.5,
    )
