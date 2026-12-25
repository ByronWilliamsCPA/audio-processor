"""Tests for the Deepgram provider: the request on the wire and the parser."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest

from audio_processor.asr.base import ASRRequest
from audio_processor.core.exceptions import ErrorCode, TranscriptionError
from tests.fixtures.asr import support


@pytest.fixture
def audio(tmp_path):
    return support.make_audio(tmp_path)


def send(audio, request, **options):
    fake = support.Vendor(support.ok("deepgram_nova3.json", {"dg-request-id": "req-1"}))
    provider = support.make_provider("deepgram", fake, **options)
    raw = provider.transcribe(audio, request)
    assert len(fake.requests) == 1
    return fake.requests[0], raw


def test_request_on_the_wire(audio):
    request, _ = send(audio, ASRRequest())

    assert request.method == "POST"
    assert (request.url.scheme, request.url.host, request.url.path) == (
        "https",
        "api.deepgram.com",
        "/v1/listen",
    )
    assert list(request.url.params.multi_items()) == [
        ("model", "nova-3"),
        ("smart_format", "true"),
        ("punctuate", "true"),
        ("diarize", "true"),
        ("utterances", "true"),
        ("paragraphs", "true"),
        ("language", "en"),
        ("mip_opt_out", "true"),
    ]
    assert request.headers["authorization"] == f"Token {support.SENTINEL_KEY}"
    assert request.headers["content-type"] == "audio/flac"
    assert request.headers["content-length"] == str(audio.size_bytes)
    assert "transfer-encoding" not in request.headers
    assert request.content == audio.path.read_bytes()


def test_key_terms_are_repeated_parameters(audio):
    terms = ("SAIF", "Chair Okonkwo", "R&D")

    request, raw = send(audio, ASRRequest(keyterms=terms))

    assert request.url.params.get_list("keyterm") == list(terms)
    assert raw.request_params["keyterm"] == list(terms)


def test_key_terms_are_not_sent_to_models_without_them(audio):
    request, _ = send(audio, ASRRequest(keyterms=("SAIF",)), model="nova-2")

    assert "keyterm" not in request.url.params
    assert request.url.params["model"] == "nova-2"


def test_utterances_are_requested_without_diarization(audio):
    request, _ = send(audio, ASRRequest(diarize=False))

    assert request.url.params["diarize"] == "false"
    assert request.url.params["utterances"] == "true"


@pytest.mark.parametrize(
    ("language", "summarized"),
    [("en", True), ("en-US", True), ("es", False), ("multi", False)],
)
def test_summaries_are_only_requested_for_english(audio, language, summarized):
    request, _ = send(audio, ASRRequest(language=language, summarize=True))

    assert request.url.params.get("summarize") == ("v2" if summarized else None)
    assert request.url.params["language"] == language


def test_no_summary_unless_asked(audio):
    request, _ = send(audio, ASRRequest())

    assert "summarize" not in request.url.params


def test_opt_out_setting_and_base_url(audio):
    request, _ = send(
        audio,
        ASRRequest(),
        mip_opt_out=False,
        base_url="https://api.eu.deepgram.com/",
    )

    assert request.url.params["mip_opt_out"] == "false"
    assert str(request.url).startswith("https://api.eu.deepgram.com/v1/listen?")


def test_raw_response_is_untouched(audio):
    _, raw = send(audio, ASRRequest())

    assert raw.body == support.fixture_bytes("deepgram_nova3.json")
    assert raw.request_id == "req-1"
    assert raw.audio_sha256 == audio.sha256
    assert (raw.provider, raw.model) == ("deepgram", "nova-3")
    assert raw.vendor_cost_usd is None
    assert support.SENTINEL_KEY not in repr(raw)


def parse(body, request=None):
    provider = support.make_provider("deepgram")
    return provider.parse(
        support.raw_response("deepgram", body), request or ASRRequest()
    )


def test_parse_recorded_response():
    result = parse(support.fixture_bytes("deepgram_nova3.json"))

    meta = result.metadata
    assert meta.duration_seconds == pytest.approx(62.183937)
    assert (meta.provider, meta.model, meta.language) == ("deepgram", "nova-3", "en")
    assert meta.word_count == 127 == len(result.words)
    assert meta.confidence_min == pytest.approx(0.628, abs=0.001)
    assert result.transcript.startswith("Good morning. I call this meeting")
    assert result.summary is None
    assert [(s.id, s.label) for s in result.speakers] == [
        ("speaker_0", "Speaker 1"),
        ("speaker_1", "Speaker 2"),
    ]
    assert len(result.utterances) == 10
    first, second = result.utterances[:2]
    assert first.id == "utt-00001"
    assert first.speaker == "speaker_0"
    assert (first.start, first.end) == (0.0, pytest.approx(10.32))
    assert first.text.endswith("Marisol, please go ahead.")
    assert second.text.startswith("Thank you, chair O'Komkwo.")
    assert second.speaker == "speaker_1"
    # The vendor cut "first item is..." off mid-sentence; ours does not.
    assert "order at 09:02 a Our first item" in first.text


def test_utterances_hold_every_word_of_the_transcript():
    result = parse(support.fixture_bytes("deepgram_nova3.json"))

    assert " ".join(u.text for u in result.utterances) == result.transcript


def test_summary_is_read_when_it_was_asked_for():
    body = support.fixture_bytes("deepgram_nova3_keyterms_summary.json")

    assert parse(body, ASRRequest(summarize=True)).summary.startswith(
        "The investment committee"
    )
    assert parse(body).summary is None


def test_unsupported_summary_is_ignored():
    data = support.fixture_json("deepgram_nova3_keyterms_summary.json")
    data["results"]["summary"] = {"result": "failure", "short": "English only."}

    result = parse(json.dumps(data).encode(), ASRRequest(summarize=True))

    assert result.summary is None


def minimal(words, **channel):
    alternative = {"transcript": "hello", "words": words}
    return {"results": {"channels": [{"alternatives": [alternative], **channel}]}}


def test_missing_values_stay_unknown():
    body = minimal([{"word": "hello", "start": 0.0, "end": 1.0}])

    result = parse(json.dumps(body).encode())

    word = result.words[0]
    assert (word.speaker, word.confidence, word.punctuated_word) == (None, None, None)
    assert result.speakers == ()
    assert result.metadata.confidence_mean is None
    assert result.metadata.duration_seconds == 0.0


def test_speakers_are_not_read_without_diarization():
    body = support.fixture_bytes("deepgram_nova3.json")

    result = parse(body, ASRRequest(diarize=False))

    assert result.speakers == ()
    assert {u.speaker for u in result.utterances} == {None}
    assert result.utterances


def test_detected_language_is_recorded():
    body = minimal([], detected_language="es")

    assert parse(json.dumps(body).encode()).metadata.language == "es"


def test_blank_words_are_skipped_and_scores_clipped():
    body = minimal(
        [
            {"word": "  ", "start": 0, "end": 1},
            {"punctuated_word": "Hi.", "start": 1, "end": 2, "confidence": 1.2},
        ]
    )

    words = parse(json.dumps(body).encode()).words

    assert [(w.word, w.confidence) for w in words] == [("Hi.", 1.0)]


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html>gateway</html>",
        b"[]",
        b'{"err_code": "Bad Request", "err_msg": "nope"}',
        b'{"request_id": "accepted-for-callback"}',
        b'{"results": {"channels": []}}',
        b'{"results": {"channels": [{"alternatives": []}]}}',
        b'{"results": {"channels": [{"alternatives": [{"transcript": "x"}]}]}}',
        b'{"results": {"channels": [{"alternatives": [{"words": []}]}]}}',
        json.dumps(minimal([{"start": 0, "end": 1}])).encode(),
        json.dumps(minimal(["hello"])).encode(),
    ],
)
def test_anything_but_a_transcript_is_a_parse_error(body):
    with pytest.raises(TranscriptionError) as error:
        parse(body)

    assert error.value.error_code == ErrorCode.TRANSCRIPT_PARSE_ERROR
    assert error.value.transient is False


def test_parse_makes_no_request():
    fake = support.Vendor(httpx.Response(500))
    provider = support.make_provider("deepgram", fake)
    raw = support.raw_response("deepgram", support.fixture_bytes("deepgram_nova3.json"))

    provider.parse(raw, ASRRequest())

    assert fake.requests == []


@pytest.mark.parametrize(
    ("seconds", "request_", "expected"),
    [
        (60.0, ASRRequest(), "0.004300"),
        (60.0, ASRRequest(keyterms=("SAIF",)), "0.005600"),
        (60.0, ASRRequest(language="multi"), "0.005200"),
        (7224.0, ASRRequest(keyterms=("SAIF",)), "0.674240"),
        (0.0, ASRRequest(), "0.000000"),
    ],
)
def test_estimated_cost(seconds, request_, expected):
    provider = support.make_provider("deepgram")

    assert provider.estimate_cost(seconds, request_) == Decimal(expected)


def test_bad_times_keep_the_word():
    body = minimal([{"word": "a", "start": 2.0, "end": 1.0}])

    word = parse(json.dumps(body).encode()).words[0]

    assert (word.start, word.end) == (2.0, 2.0)


@pytest.mark.parametrize(
    ("requested", "languages", "reported"),
    [
        ("multi", ["es", "en"], "es"),
        ("multi", [], "multi"),
        ("multi", None, "multi"),
        ("en", ["es"], "en"),
    ],
)
def test_multilingual_reports_the_most_spoken_language(requested, languages, reported):
    body = minimal([{"word": "hello", "start": 0.0, "end": 1.0}])
    if languages is not None:
        body["results"]["channels"][0]["alternatives"][0]["languages"] = languages

    result = parse(json.dumps(body).encode(), ASRRequest(language=requested))

    assert result.metadata.language == reported
