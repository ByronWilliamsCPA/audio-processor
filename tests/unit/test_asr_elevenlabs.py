"""Tests for the ElevenLabs provider: the request on the wire and the parser."""

from __future__ import annotations

import json
import math
from decimal import Decimal
from email.parser import BytesParser
from email.policy import HTTP

import pytest

from audio_processor.asr.base import ASRRequest
from audio_processor.core.exceptions import ErrorCode, TranscriptionError
from audio_processor.core.models import UtteranceKind
from tests.fixtures.asr import support


@pytest.fixture
def audio(tmp_path):
    return support.make_audio(tmp_path)


def multipart(request):
    """Decode a multipart body into (form fields, file parts)."""
    header = f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
    message = BytesParser(policy=HTTP).parsebytes(header + request.content)
    fields, files = [], []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        content = part.get_payload(decode=True)
        if part.get_filename():
            files.append((name, part.get_filename(), part.get_content_type(), content))
        else:
            fields.append((name, content.decode()))
    return fields, files


def send(audio, request, headers=None):
    fake = support.Vendor(support.ok("elevenlabs_scribe_v3.json", headers))
    provider = support.make_provider("elevenlabs", fake)
    raw = provider.transcribe(audio, request)
    assert len(fake.requests) == 1
    return fake.requests[0], raw


def test_request_on_the_wire(audio):
    request, raw = send(audio, ASRRequest(keyterms=("SAIF", "Chair Okonkwo")))

    assert request.method == "POST"
    assert str(request.url) == "https://api.elevenlabs.io/v1/speech-to-text"
    assert request.headers["xi-api-key"] == support.SENTINEL_KEY
    assert "authorization" not in request.headers
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert request.headers["content-length"] == str(len(request.content))

    fields, files = multipart(request)
    assert fields == [
        ("model_id", "scribe_v3"),
        ("diarize", "true"),
        ("timestamps_granularity", "word"),
        ("tag_audio_events", "true"),
        ("language_code", "en"),
        ("keyterms", "SAIF"),
        ("keyterms", "Chair Okonkwo"),
    ]
    assert files == [("file", "audio.flac", "audio/flac", audio.path.read_bytes())]
    assert raw.request_params["keyterms"] == ["SAIF", "Chair Okonkwo"]


@pytest.mark.parametrize(
    ("language", "sent"),
    [("en-US", "en"), ("es", "es"), ("multi", None), ("", None)],
)
def test_language_code(audio, language, sent):
    request, _ = send(audio, ASRRequest(language=language, diarize=False))

    fields = dict(multipart(request)[0])
    assert fields.get("language_code") == sent
    assert fields["diarize"] == "false"


def test_nothing_unwanted_is_sent(audio):
    request, _ = send(audio, ASRRequest(summarize=True))

    names = {name for name, _ in multipart(request)[0]}
    assert names == {
        "model_id",
        "diarize",
        "timestamps_granularity",
        "tag_audio_events",
        "language_code",
    }


def test_cost_and_id_come_from_the_response_headers(audio):
    headers = support.fixture_json("elevenlabs_scribe_v3_keyterms.headers.json")

    _, raw = send(audio, ASRRequest(), {**headers, "transcription-id": "t-1"})

    assert raw.vendor_cost_usd == Decimal("0.0044")
    assert raw.request_id == "t-1"
    assert raw.body == support.fixture_bytes("elevenlabs_scribe_v3.json")


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"fiat-cost-before-overages": "free"},
        {"fiat-cost-before-overages": "-1"},
        {"fiat-cost-before-overages": "NaN"},
        {"fiat-cost-before-overages": "0.5", "fiat-currency": "eur"},
    ],
)
def test_unusable_cost_headers_are_ignored(audio, headers):
    _, raw = send(audio, ASRRequest(), headers)

    assert raw.vendor_cost_usd is None


def parse(body, request=None):
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    provider = support.make_provider("elevenlabs")
    return provider.parse(
        support.raw_response("elevenlabs", body), request or ASRRequest()
    )


def test_parse_recorded_response():
    data = support.fixture_json("elevenlabs_scribe_v3.json")
    result = parse(support.fixture_bytes("elevenlabs_scribe_v3.json"))

    meta = result.metadata
    assert (meta.provider, meta.model, meta.language) == (
        "elevenlabs",
        "scribe_v3",
        "en",
    )
    assert meta.duration_seconds == 62.12
    assert meta.word_count == 126
    assert result.transcript == data["text"]
    assert [s.id for s in result.speakers] == [f"speaker_{i}" for i in range(4)]
    assert len(result.utterances) == 10
    assert result.utterances[7].text == "So moved."
    assert result.utterances[7].speaker == "speaker_3"
    assert " ".join(u.text for u in result.utterances) == data["text"]
    logprobs = [w["logprob"] for w in data["words"] if w["type"] == "word"]
    assert meta.confidence_min == pytest.approx(math.exp(min(logprobs)))
    assert [w.confidence for w in result.words] == pytest.approx(
        [math.exp(value) for value in logprobs]
    )


def word(text, start, end, kind="word", speaker="speaker_0", logprob=0.0):
    return {
        "text": text,
        "start": start,
        "end": end,
        "type": kind,
        "speaker_id": speaker,
        "logprob": logprob,
    }


def test_audio_events_are_kept_apart_from_speech():
    body = {
        "language_code": "eng",
        "text": "Well (laughter) yes.",
        "words": [
            word("Well", 0, 1),
            word(" ", 1, 1.1, "spacing"),
            word("(laughter)", 1.1, 2, "audio_event", logprob=-5),
            word(" ", 2, 2.1, "spacing"),
            word("yes.", 2.1, 3),
        ],
        "audio_duration_secs": 3.0,
    }

    result = parse(body)

    assert [(u.kind, u.text, u.speaker) for u in result.utterances] == [
        (UtteranceKind.SPEECH, "Well yes.", "speaker_0"),
        (UtteranceKind.AUDIO_EVENT, "(laughter)", None),
    ]
    assert result.metadata.word_count == 2
    assert result.metadata.confidence_min == 1.0
    assert result.speakers[0].utterance_count == 1


def test_scripts_without_spaces_are_not_spaced():
    body = {
        "text": "\u4f1a\u8b70 ok",
        "words": [
            word("\u4f1a", 0, 1),
            word("\u8b70", 1, 2),
            word(" ", 2, 2, "spacing"),
            word("ok", 2, 3),
        ],
    }

    assert parse(body).utterances[0].text == "\u4f1a\u8b70 ok"


def test_words_are_spaced_when_there_are_no_spacing_items():
    body = {"text": "a b", "words": [word("a", 0, 1), word("b", 1, 2)]}

    assert parse(body).utterances[0].text == "a b"


@pytest.mark.parametrize(
    ("text", "items"),
    [
        # Japanese gets no spacing items at all.
        ("\u4eca\u65e5\u306f\u3002", ["\u4eca", "\u65e5", "\u306f", "\u3002"]),
        # Only the space the vendor wrote is kept.
        ("\u4f1a\u8b70 ok", ["\u4f1a", "\u8b70", "ok"]),
    ],
    ids=["japanese", "one-space"],
)
def test_languages_without_spacing_items_follow_the_vendor_text(text, items):
    words = [word(item, i, i + 1) for i, item in enumerate(items)]
    body = {"language_code": "jpn", "text": text, "words": words}

    result = parse(body, ASRRequest(language="multi"))

    assert [u.text for u in result.utterances] == [text]
    assert [w.word for w in result.words] == items


def test_no_speakers_when_they_were_not_asked_for():
    body = {"text": "a", "words": [word("a", 0, 1, speaker="speaker_1")]}

    result = parse(body, ASRRequest(diarize=False))

    assert result.words[0].speaker is None
    assert result.speakers == ()


def test_missing_values_stay_unknown():
    body = {"text": "hi", "words": [{"text": "hi"}]}

    result = parse(body)

    only = result.words[0]
    assert (only.speaker, only.confidence, only.start, only.end) == (None, None, 0, 0)
    assert result.utterances[0].text == "hi"


def test_unexpected_speaker_ids_are_unknown():
    body = {"text": "a", "words": [word("a", 0, 1, speaker="agent")]}

    assert parse(body).words[0].speaker is None


@pytest.mark.parametrize(
    ("detected", "language"),
    [
        ("spa", "es"),
        ("swe", "sv"),
        ("ara", "ar"),
        ("tur", "tr"),
        ("vie", "vi"),
        ("ukr", "uk"),
        ("cmn", "zh"),
        # Cantonese has no two-letter code.
        ("yue", "yue"),
    ],
)
def test_detected_language_uses_two_letters(detected, language):
    body = {"text": "a", "language_code": detected, "words": [word("a", 0, 1)]}

    result = parse(body, ASRRequest(language="multi"))

    assert result.metadata.language == language


@pytest.mark.parametrize(
    "body",
    [
        b"nonsense",
        b'{"message": "Request accepted", "request_id": "x"}',
        b'{"text": "a"}',
        b'{"words": []}',
        b'{"text": "a", "words": [{"type": "word"}]}',
        b'{"transcripts": []}',
    ],
)
def test_anything_but_a_transcript_is_a_parse_error(body):
    with pytest.raises(TranscriptionError) as error:
        parse(body)

    assert error.value.error_code == ErrorCode.TRANSCRIPT_PARSE_ERROR


@pytest.mark.parametrize(
    ("request_", "expected"),
    [(ASRRequest(), "0.200000"), (ASRRequest(keyterms=("SAIF",)), "0.250000")],
)
def test_estimated_cost(request_, expected):
    provider = support.make_provider("elevenlabs")

    assert provider.estimate_cost(3600.0, request_) == Decimal(expected)


def test_blank_words_act_as_spacing_and_bad_times_keep_the_word():
    body = {
        "text": "a b",
        "words": [
            word("a", 0, 1),
            word(" ", 1, 1),
            word("b", 5, 4),
        ],
    }

    result = parse(body, ASRRequest(language="multi"))

    assert [(w.word, w.start, w.end) for w in result.words] == [
        ("a", 0.0, 1.0),
        ("b", 5.0, 5.0),
    ]
    assert " ".join(u.text for u in result.utterances) == "a b"
    # Detection was asked for and the response names no language.
    assert result.metadata.language == "multi"
