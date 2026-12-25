#!/usr/bin/env python3
"""Fuzz what happens to a vendor response after it has been paid for.

The parsers read bytes a vendor sent, and the output files are built from what
they found. Whatever those bytes hold, the job must either produce every output
file or fail as TRANSCRIPT_PARSE_ERROR or NO_SPEECH. Anything else is a crash:
the job would end with the wrong code, usually INTERNAL_ERROR, and the paid
response unused.

Most inputs are responses with the right shape and some wrong values, so that
the fuzzer gets past the first check; a few are arbitrary bytes.

Usage:
    uv run --python 3.12 --frozen --all-extras --with atheris==3.1.0 \
        python fuzz/fuzz_vendor_response.py -max_total_time=60
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import atheris
import structlog

if TYPE_CHECKING:
    from collections.abc import Callable

with atheris.instrument_imports(include=["audio_processor"]):
    from pydantic import SecretStr

    from audio_processor.asr.base import ASRProvider, ASRRequest, RawTranscription
    from audio_processor.asr.deepgram import DeepgramProvider
    from audio_processor.asr.elevenlabs import ElevenLabsProvider
    from audio_processor.core.exceptions import ErrorCode, ProjectBaseError
    from audio_processor.core.models import ArtifactContext, TranscriptionResult
    from audio_processor.services.transcript_formatter import render_artifacts

_PROVIDERS: dict[str, ASRProvider] = {
    "deepgram": DeepgramProvider(SecretStr("unused")),
    "elevenlabs": ElevenLabsProvider(SecretStr("unused")),
}
_WORDS = [
    "Good",
    "morning.",
    "Why?",
    "4.7%",
    "Ünïcode",
    "日本語",
    "...",
    "-->",
    "<b>&amp;</b>",
    "a" * 90,
    "",
    " ",
]
_LANGUAGES = ["en", "en-US", "multi", "de", "ja", "auto"]
_EXPECTED_CODES = {ErrorCode.TRANSCRIPT_PARSE_ERROR, ErrorCode.NO_SPEECH}
# Long inputs from the start. libFuzzer's default begins with a few bytes, which
# is too little to build a response with words in it. An option given on the
# command line comes later and therefore wins.
_OPTIONS = ["-len_control=0", "-max_len=4096"]


def _junk(fdp: atheris.FuzzedDataProvider, depth: int = 0) -> object:
    """Make a value of a type or size the parser did not expect."""
    makers: list[Callable[[], object]] = [
        lambda: None,
        fdp.ConsumeBool,
        lambda: fdp.ConsumeIntInRange(-10, 100_000),
        lambda: 10 ** fdp.ConsumeIntInRange(10, 400),  # Larger than any float.
        fdp.ConsumeFloat,  # Includes NaN and the infinities.
        lambda: fdp.ConsumeUnicode(12),  # Includes lone surrogates.
        lambda: "speaker_" + "9" * fdp.ConsumeIntInRange(1, 5000),
    ]
    if depth < 2:
        makers += [
            lambda: [_junk(fdp, depth + 1) for _ in range(fdp.ConsumeIntInRange(0, 3))],
            lambda: {fdp.ConsumeUnicode(8): _junk(fdp, depth + 1)},
        ]
    return makers[fdp.ConsumeIntInRange(0, len(makers) - 1)]()


def _rarely(fdp: atheris.FuzzedDataProvider, chances: int) -> bool:
    """Say yes about once in ``chances`` times.

    A used-up input gives the low end of every range, so the rare choice sits
    at the high end. Short inputs then still build a well-formed response.
    """
    return fdp.ConsumeIntInRange(1, chances) == chances


def _maybe(fdp: atheris.FuzzedDataProvider, value: object) -> object:
    """Keep the expected value, or now and then replace it."""
    return _junk(fdp) if _rarely(fdp, 16) else value


def _text(fdp: atheris.FuzzedDataProvider) -> str:
    if fdp.ConsumeBool():
        return fdp.PickValueInList(_WORDS)
    return fdp.ConsumeUnicode(16)


def _times(
    fdp: atheris.FuzzedDataProvider, clock: list[float]
) -> tuple[object, object]:
    """Advance the clock and return a start and an end."""
    clock[0] += fdp.ConsumeFloatInRange(-1.0, 8.0)
    start = clock[0]
    clock[0] += fdp.ConsumeFloatInRange(-0.5, 4.0)
    return _maybe(fdp, start), _maybe(fdp, clock[0])


def _deepgram(fdp: atheris.FuzzedDataProvider) -> object:
    clock = [0.0]
    words = []
    for _ in range(fdp.ConsumeIntInRange(0, 12)):
        start, end = _times(fdp, clock)
        word = {
            "word": _maybe(fdp, _text(fdp)),
            "punctuated_word": _maybe(fdp, _text(fdp)),
            "start": start,
            "end": end,
            "confidence": _maybe(fdp, fdp.ConsumeProbability()),
            "speaker": _maybe(fdp, fdp.ConsumeIntInRange(0, 3)),
        }
        words.append(_maybe(fdp, word))
    alternative = {
        "transcript": _maybe(fdp, _text(fdp)),
        "languages": _maybe(fdp, [fdp.PickValueInList(_LANGUAGES)]),
        "words": _maybe(fdp, words),
    }
    channel = {
        "detected_language": _maybe(fdp, fdp.PickValueInList([None, "en", "fr"])),
        "alternatives": _maybe(fdp, [_maybe(fdp, alternative)]),
    }
    summary = {
        "result": _maybe(fdp, "success"),
        "short": _maybe(fdp, _text(fdp)),
    }
    results = {
        "channels": _maybe(fdp, [_maybe(fdp, channel)]),
        "summary": _maybe(fdp, summary),
    }
    return {
        "metadata": _maybe(fdp, {"duration": _maybe(fdp, clock[0])}),
        "results": _maybe(fdp, results),
    }


def _elevenlabs(fdp: atheris.FuzzedDataProvider) -> object:
    clock = [0.0]
    items = []
    for _ in range(fdp.ConsumeIntInRange(0, 16)):
        start, end = _times(fdp, clock)
        item = {
            "type": _maybe(
                fdp, fdp.PickValueInList(["word", "word", "spacing", "audio_event"])
            ),
            "text": _maybe(fdp, _text(fdp)),
            "start": start,
            "end": end,
            "logprob": _maybe(fdp, -fdp.ConsumeFloatInRange(0.0, 20.0)),
            "speaker_id": _maybe(fdp, f"speaker_{fdp.ConsumeIntInRange(0, 3)}"),
        }
        items.append(_maybe(fdp, item))
    return {
        "text": _maybe(fdp, _text(fdp)),
        "language_code": _maybe(fdp, fdp.PickValueInList(["eng", "deu", "xyz"])),
        "audio_duration_secs": _maybe(fdp, clock[0]),
        "words": _maybe(fdp, items),
    }


_BUILDERS = {"deepgram": _deepgram, "elevenlabs": _elevenlabs}


def _parse(
    fdp: atheris.FuzzedDataProvider, vendor: str, request: ASRRequest
) -> TranscriptionResult:
    if _rarely(fdp, 16):
        body = fdp.ConsumeBytes(400)
    else:
        body = json.dumps(_BUILDERS[vendor](fdp)).encode()
    raw = RawTranscription(
        provider=vendor,
        model=_PROVIDERS[vendor].model,
        body=body,
        request_params={},
        audio_sha256="0" * 64,
        received_at=datetime(2026, 1, 1, tzinfo=UTC),
        elapsed_seconds=1.0,
    )
    return _PROVIDERS[vendor].parse(raw, request)


def test_one_input(data: bytes) -> None:
    """Parse one generated response and build the output files from it.

    Args:
        data (bytes): Bytes chosen by the fuzzer.
    """
    fdp = atheris.FuzzedDataProvider(data)
    vendor = fdp.PickValueInList(list(_PROVIDERS))
    request = ASRRequest(
        language=fdp.PickValueInList(_LANGUAGES),
        diarize=fdp.ConsumeBool(),
        summarize=fdp.ConsumeBool(),
    )
    try:
        result = _parse(fdp, vendor, request)
        other = "elevenlabs" if vendor == "deepgram" else "deepgram"
        second = _parse(fdp, other, request) if _rarely(fdp, 8) else None
        artifacts = render_artifacts(
            result,
            ArtifactContext(
                job_id="00000000-0000-4000-8000-000000000000",
                # The client chooses the name; the duration comes from ffprobe.
                source_filename=fdp.ConsumeUnicode(24),
                audio_sha256="0" * 64,
                audio_duration_seconds=fdp.ConsumeFloatInRange(0.001, 36_000.0),
                secondary_result=second,
            ),
        )
    except ProjectBaseError as error:
        if error.error_code in _EXPECTED_CODES:
            return
        raise
    for content in artifacts.values():
        # What the artifact store does with each file.
        _ = content.encode("utf-8")


def main() -> None:
    """Run the fuzzer with libFuzzer's command line options."""
    # The parsers log every repair; thousands of lines would hide a crash.
    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL)
    )
    atheris.Setup([sys.argv[0], *_OPTIONS, *sys.argv[1:]], test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
