"""Tests for the billed-call rules of ``run_transcription``.

Real providers talk to a fake transport; the saved files are real files.
"""

from __future__ import annotations

import json
import logging
import socket
import subprocess
import sys
import textwrap
from decimal import Decimal

import httpx
import pytest

from audio_processor.asr.base import ASRRequest
from audio_processor.asr.deepgram import DeepgramProvider
from audio_processor.asr.raw_store import RawStore, request_fingerprint
from audio_processor.asr.service import run_transcription
from audio_processor.core.exceptions import ErrorCode, TranscriptionError
from tests.fixtures.asr import support

SLEPT_ONCE = [1.0]


@pytest.fixture
def audio(tmp_path):
    return support.make_audio(tmp_path)


@pytest.fixture
def store(tmp_path):
    return RawStore(tmp_path / "job")


@pytest.fixture
def waits():
    return []


def run(vendor, audio, store, fake, waits=None, request=None, **options):
    waits = [] if waits is None else waits
    return run_transcription(
        support.make_provider(vendor, fake),
        audio,
        request or ASRRequest(),
        store=store,
        sleep=waits.append,
        **options,
    )


def fail(vendor, audio, store, fake, waits=None, **options):
    with pytest.raises(TranscriptionError) as error:
        run(vendor, audio, store, fake, waits, **options)
    return error.value


def fingerprint(vendor, audio, request=None):
    provider = support.make_provider(vendor)
    return request_fingerprint(
        provider=provider.name,
        model=provider.model,
        audio_sha256=audio.sha256,
        request_params=provider.request_params(request or ASRRequest()),
    )


def assert_key_not_on_disk(store):
    for path in store.directory.glob("*"):
        assert support.SENTINEL_KEY.encode() not in path.read_bytes()


# --------------------------------------------------------------------------
# One call, saved, then reused
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("vendor", "cost"),
    [("deepgram", Decimal("0.004457")), ("elevenlabs", Decimal("0.0035"))],
)
def test_one_call_saved_and_complete(vendor, cost, audio, store):
    fake = support.Vendor(support.vendor_ok(vendor))

    outcome = run(vendor, audio, store, fake)

    assert len(fake.requests) == 1
    assert (outcome.reused, outcome.attempts) == (False, 1)
    meta = outcome.result.metadata
    # Deepgram reports no cost, so the list price of its duration is used.
    assert meta.cost_usd == cost
    assert meta.processing_time_seconds == outcome.raw.elapsed_seconds >= 0
    assert meta.provider == vendor
    assert store.load(vendor, fingerprint(vendor, audio)) == outcome.raw
    assert store.pending_call(vendor) is None
    assert_key_not_on_disk(store)


@pytest.mark.parametrize("vendor", support.VENDORS)
def test_a_saved_response_is_reused(vendor, audio, store):
    first = run(vendor, audio, store, support.Vendor(support.vendor_ok(vendor)))
    fake = support.Vendor(httpx.ConnectError)

    second = run(vendor, audio, store, fake)

    assert fake.requests == []
    assert (second.reused, second.attempts) == (True, 0)
    assert second.result == first.result
    assert second.raw == first.raw


def test_reordered_key_terms_reuse_but_changed_ones_call(audio, store):
    fake = support.Vendor(support.vendor_ok("deepgram"))
    run("deepgram", audio, store, fake, request=ASRRequest(keyterms=("a", "b")))

    run("deepgram", audio, store, fake, request=ASRRequest(keyterms=("b", "a")))
    assert len(fake.requests) == 1

    run("deepgram", audio, store, fake, request=ASRRequest(keyterms=("a", "c")))
    assert len(fake.requests) == 2


def test_other_audio_or_vendor_calls_again(tmp_path, store):
    audio = support.make_audio(tmp_path)
    deepgram = support.Vendor(support.vendor_ok("deepgram"))
    run("deepgram", audio, store, deepgram)

    other = support.make_audio(tmp_path, content=b"fLaC different")
    run("deepgram", other, store, deepgram)
    elevenlabs = support.Vendor(support.vendor_ok("elevenlabs"))
    run("elevenlabs", other, store, elevenlabs)

    assert (len(deepgram.requests), len(elevenlabs.requests)) == (2, 1)
    assert len(list(store.directory.glob("*.response.json"))) == 3


def test_one_recording_reuses_its_response_after_a_change(tmp_path, store):
    """A job run again under other settings or another FFmpeg pays nothing more."""
    audio = support.make_audio(tmp_path)
    fake = support.Vendor(support.vendor_ok("deepgram"))
    first = run("deepgram", audio, store, fake, reuse_any_saved=True)
    rebuilt = support.make_audio(tmp_path, content=b"fLaC another encoder tag")
    other_model = support.make_provider("deepgram", fake, model="nova-2")

    again = run_transcription(
        other_model,
        rebuilt,
        ASRRequest(keyterms=("new",)),
        store=store,
        reuse_any_saved=True,
    )

    assert len(fake.requests) == 1
    assert (again.reused, again.attempts) == (True, 0)
    # What is recorded is what was sent and answered, not what is configured now.
    assert again.raw == first.raw
    assert again.result.metadata.model == "nova-3"
    assert store.pending_call("deepgram") is None


def test_an_earlier_response_that_is_damaged_is_not_paid_for_again(tmp_path, store):
    audio = support.make_audio(tmp_path)
    fake = support.Vendor(support.vendor_ok("deepgram"))
    run("deepgram", audio, store, fake, reuse_any_saved=True)
    saved = store.response_path("deepgram", fingerprint("deepgram", audio))
    saved.write_bytes(b"{}")
    rebuilt = support.make_audio(tmp_path, content=b"fLaC another encoder tag")

    error = fail("deepgram", rebuilt, store, fake, reuse_any_saved=True)

    assert error.error_code == ErrorCode.OUTCOME_UNKNOWN
    assert len(fake.requests) == 1


def test_another_vendors_response_is_not_reused(audio, store):
    run("deepgram", audio, store, support.Vendor(support.vendor_ok("deepgram")))
    fake = support.Vendor(support.vendor_ok("elevenlabs"))

    outcome = run("elevenlabs", audio, store, fake, reuse_any_saved=True)

    assert (outcome.reused, len(fake.requests)) == (False, 1)


def test_saved_before_parsing(audio, store):
    """A response that cannot be parsed is kept and never paid for again."""
    fake = support.Vendor(httpx.Response(200, content=b'{"unexpected": true}'))

    first = fail("deepgram", audio, store, fake)
    second = fail("deepgram", audio, store, fake)

    assert first.error_code == ErrorCode.TRANSCRIPT_PARSE_ERROR
    assert second.error_code == ErrorCode.TRANSCRIPT_PARSE_ERROR
    assert len(fake.requests) == 1
    path = store.response_path("deepgram", fingerprint("deepgram", audio))
    assert path.read_bytes() == b'{"unexpected": true}'
    assert store.pending_call("deepgram") is None


def test_a_parser_bug_is_fixed_without_a_second_call(audio, store):
    class BrokenParser(DeepgramProvider):
        def parse(self, raw, request):
            return {}["missing"]

    fake = support.Vendor(support.vendor_ok("deepgram"))
    broken = BrokenParser(support.SecretStr("k"), client=fake.client())

    with pytest.raises(TranscriptionError) as error:
        run_transcription(broken, audio, ASRRequest(), store=store)
    fixed = run("deepgram", audio, store, fake)

    assert error.value.error_code == ErrorCode.TRANSCRIPT_PARSE_ERROR
    assert error.value.__context__ is None or error.value.__suppress_context__
    assert (fixed.reused, len(fake.requests)) == (True, 1)


@pytest.mark.parametrize(
    ("vendor", "body"),
    [
        (
            "deepgram",
            {
                "results": {
                    "channels": [{"alternatives": [{"transcript": "", "words": []}]}]
                }
            },
        ),
        ("elevenlabs", {"text": "", "words": []}),
        (
            "elevenlabs",
            {
                "text": "(music)",
                "words": [
                    {"text": "(music)", "start": 0, "end": 9, "type": "audio_event"}
                ],
            },
        ),
    ],
    ids=["deepgram-silence", "elevenlabs-silence", "elevenlabs-only-music"],
)
def test_no_speech_fails_and_is_not_paid_twice(vendor, body, audio, store):
    fake = support.Vendor(httpx.Response(200, json=body))

    first = fail(vendor, audio, store, fake)
    second = fail(vendor, audio, store, fake)

    assert first.error_code == second.error_code == ErrorCode.NO_SPEECH
    assert len(fake.requests) == 1


def test_missing_vendor_duration_uses_the_measured_one(audio, store):
    body = {"text": "hi", "words": [{"text": "hi", "start": 0, "end": 1}]}

    outcome = run(
        "elevenlabs", audio, store, support.Vendor(httpx.Response(200, json=body))
    )

    assert outcome.result.metadata.duration_seconds == audio.duration_seconds


# --------------------------------------------------------------------------
# Which failures are repeated (ADR-007)
# --------------------------------------------------------------------------

# failure, Deepgram (requests, code, rerun calls), ElevenLabs (the same)
# "rerun calls" is False when a later run must answer OUTCOME_UNKNOWN.
TIMEOUT = ErrorCode.ASR_TIMEOUT
ERROR = ErrorCode.ASR_ERROR
AUTH = ErrorCode.ASR_AUTH_ERROR
TABLE = [
    (httpx.ConnectError, (3, ERROR, True), (3, ERROR, True)),
    (httpx.ConnectTimeout, (3, TIMEOUT, True), (3, TIMEOUT, True)),
    (429, (3, ERROR, True), (3, ERROR, True)),
    (500, (3, ERROR, True), (1, ERROR, False)),
    (502, (3, ERROR, True), (1, ERROR, False)),
    (503, (3, ERROR, True), (1, ERROR, False)),
    (504, (1, TIMEOUT, False), (1, TIMEOUT, False)),
    (httpx.ReadTimeout, (1, TIMEOUT, False), (1, TIMEOUT, False)),
    (httpx.WriteTimeout, (1, TIMEOUT, False), (1, TIMEOUT, False)),
    (httpx.RemoteProtocolError, (1, ERROR, False), (1, ERROR, False)),
    (400, (1, ERROR, True), (1, ERROR, True)),
    (401, (1, AUTH, True), (1, AUTH, True)),
    (403, (1, AUTH, True), (1, AUTH, True)),
    (422, (1, ERROR, True), (1, ERROR, True)),
]


@pytest.mark.parametrize("vendor", support.VENDORS)
@pytest.mark.parametrize(
    ("failure", "deepgram", "elevenlabs"),
    TABLE,
    ids=[str(getattr(row[0], "__name__", row[0])) for row in TABLE],
)
def test_retry_table(vendor, failure, deepgram, elevenlabs, audio, store, caplog):
    caplog.set_level(logging.DEBUG)
    requests, code, rerun_calls = deepgram if vendor == "deepgram" else elevenlabs
    answer = httpx.Response(failure) if isinstance(failure, int) else failure
    fake = support.Vendor(answer)

    error = fail(vendor, audio, store, fake)

    assert (len(fake.requests), error.error_code) == (requests, code)
    assert_key_not_on_disk(store)
    assert support.SENTINEL_KEY not in caplog.text
    assert support.SENTINEL_KEY not in str(error.to_dict())

    again = support.Vendor(support.vendor_ok(vendor))
    if rerun_calls:
        assert run(vendor, audio, store, again).attempts == 1
    else:
        assert fail(vendor, audio, store, again).error_code == (
            ErrorCode.OUTCOME_UNKNOWN
        )
        assert again.requests == []


@pytest.mark.parametrize("vendor", support.VENDORS)
def test_retry_then_success(vendor, audio, store, waits):
    fake = support.Vendor(httpx.Response(429), support.vendor_ok(vendor))

    outcome = run(vendor, audio, store, fake, waits)

    assert (outcome.attempts, len(fake.requests), waits) == (2, 2, SLEPT_ONCE)
    assert store.pending_call(vendor) is None


def test_backoff_doubles(audio, store, waits):
    fake = support.Vendor(httpx.Response(503))

    error = fail("deepgram", audio, store, fake, waits, max_attempts=4)

    assert waits == [1.0, 2.0, 4.0]
    assert len(fake.requests) == 4
    assert error.transient is True


def test_backoff_is_capped(audio, store, waits):
    fake = support.Vendor(httpx.Response(503))

    fail("deepgram", audio, store, fake, waits, max_attempts=8)

    assert waits == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]


@pytest.mark.parametrize("seconds", [0, 7, 120])
def test_retry_after_is_honoured(seconds, audio, store, waits):
    limited = httpx.Response(429, headers={"Retry-After": str(seconds)})
    fake = support.Vendor(limited, support.vendor_ok("elevenlabs"))

    run("elevenlabs", audio, store, fake, waits)

    assert waits == [float(seconds)]


def test_a_very_long_retry_after_is_not_slept_through(audio, store, waits):
    fake = support.Vendor(httpx.Response(429, headers={"Retry-After": "3600"}))

    error = fail("deepgram", audio, store, fake, waits)

    assert (waits, len(fake.requests), error.transient) == ([], 1, True)
    assert store.pending_call("deepgram") is None


def test_sleep_can_stop_the_retries(audio, store):
    class DeadlineError(Exception):
        pass

    def sleep(_seconds):
        raise DeadlineError

    fake = support.Vendor(httpx.Response(429))

    with pytest.raises(DeadlineError):
        run_transcription(
            support.make_provider("deepgram", fake),
            audio,
            ASRRequest(),
            store=store,
            sleep=sleep,
        )

    assert len(fake.requests) == 1
    assert store.pending_call("deepgram") is None


def test_max_attempts_one_never_waits(audio, store, waits):
    fake = support.Vendor(httpx.ConnectError)

    fail("deepgram", audio, store, fake, waits, max_attempts=1)

    assert (len(fake.requests), waits) == (1, [])


def test_max_attempts_must_be_positive(audio, store):
    with pytest.raises(ValueError, match="at least 1"):
        run("deepgram", audio, store, support.Vendor(), max_attempts=0)


# --------------------------------------------------------------------------
# Unknown outcomes
# --------------------------------------------------------------------------


@pytest.mark.parametrize("vendor", support.VENDORS)
def test_a_started_call_with_nothing_saved_is_not_repeated(vendor, audio, store):
    store.begin_call(vendor, fingerprint(vendor, audio))
    fake = support.Vendor(support.vendor_ok(vendor))

    error = fail(vendor, audio, store, fake)

    assert error.error_code == ErrorCode.OUTCOME_UNKNOWN
    assert error.transient is False
    assert fake.requests == []


def test_changed_parameters_do_not_bypass_an_unknown_outcome(audio, store):
    fail("deepgram", audio, store, support.Vendor(httpx.ReadTimeout))
    fake = support.Vendor(support.vendor_ok("deepgram"))

    error = fail("deepgram", audio, store, fake, request=ASRRequest(keyterms=("new",)))

    assert error.error_code == ErrorCode.OUTCOME_UNKNOWN
    assert fake.requests == []


def test_a_person_can_allow_another_attempt(audio, store):
    fail("deepgram", audio, store, support.Vendor(httpx.ReadTimeout))
    store.clear_call("deepgram")

    outcome = run(
        "deepgram", audio, store, support.Vendor(support.vendor_ok("deepgram"))
    )

    assert outcome.attempts == 1


def test_an_unexpected_exception_counts_as_unknown(audio, store):
    with pytest.raises(RuntimeError):
        run("deepgram", audio, store, support.Vendor(RuntimeError))
    fake = support.Vendor(support.vendor_ok("deepgram"))

    error = fail("deepgram", audio, store, fake)

    assert error.error_code == ErrorCode.OUTCOME_UNKNOWN
    assert fake.requests == []


def test_a_marker_left_after_saving_does_not_block_reuse(audio, store):
    fake = support.Vendor(support.vendor_ok("deepgram"))
    run("deepgram", audio, store, fake)
    # A crash after the save but before the marker was removed.
    store.begin_call("deepgram", fingerprint("deepgram", audio))

    outcome = run("deepgram", audio, store, fake)

    assert (outcome.reused, len(fake.requests)) == (True, 1)
    assert store.pending_call("deepgram") is None


def test_reuse_keeps_the_marker_of_a_different_request(audio, store):
    run("deepgram", audio, store, support.Vendor(support.vendor_ok("deepgram")))
    store.begin_call("deepgram", "another-request")

    outcome = run("deepgram", audio, store, support.Vendor())

    assert outcome.reused is True
    assert store.pending_call("deepgram") == "another-request"


def test_a_response_saved_while_claiming_is_reused(audio, tmp_path):
    """Another run can save between the first look and the claim."""
    other = RawStore(tmp_path / "job")

    class Racing(RawStore):
        def begin_call(self, provider, key):
            run("deepgram", audio, other, support.Vendor(support.vendor_ok("deepgram")))
            return super().begin_call(provider, key)

    fake = support.Vendor(httpx.ConnectError)

    outcome = run("deepgram", audio, Racing(tmp_path / "job"), fake)

    assert outcome.reused is True
    assert fake.requests == []
    assert other.pending_call("deepgram") is None


def test_a_damaged_saved_response_is_not_replaced(audio, store):
    fake = support.Vendor(support.vendor_ok("deepgram"))
    run("deepgram", audio, store, fake)
    store.response_path("deepgram", fingerprint("deepgram", audio)).write_bytes(b"{")

    error = fail("deepgram", audio, store, fake)

    assert error.error_code == ErrorCode.OUTCOME_UNKNOWN
    assert len(fake.requests) == 1


def test_a_response_that_cannot_be_saved(audio, store):
    # A directory where the file should go makes the real write fail.
    store.response_path("deepgram", fingerprint("deepgram", audio)).mkdir(parents=True)
    fake = support.Vendor(support.vendor_ok("deepgram"))

    error = fail("deepgram", audio, store, fake)

    assert error.error_code == ErrorCode.INTERNAL_ERROR
    assert len(fake.requests) == 1
    assert store.pending_call("deepgram") == fingerprint("deepgram", audio)


@pytest.mark.parametrize("vendor", support.VENDORS)
@pytest.mark.parametrize(
    "request_",
    [ASRRequest(keyterms=("Acme\udcff",)), ASRRequest(language="en\udcff")],
    ids=["keyterm", "language"],
)
def test_text_that_cannot_be_sent_leaves_no_marker(vendor, request_, audio, store):
    fake = support.Vendor(support.vendor_ok(vendor))

    error = fail(vendor, audio, store, fake, request=request_)

    assert error.error_code == ErrorCode.INTERNAL_ERROR
    assert error.transient is False
    assert fake.requests == []
    assert store.pending_call(vendor) is None
    assert run(vendor, audio, store, fake).attempts == 1


def test_nothing_is_sent_if_the_call_cannot_be_recorded(audio, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    fake = support.Vendor(support.vendor_ok("deepgram"))

    error = fail("deepgram", audio, RawStore(blocker / "job"), fake)

    assert error.error_code == ErrorCode.INTERNAL_ERROR
    assert fake.requests == []


def test_a_worker_killed_during_a_call(audio, store):
    """Kill a real process mid-request; the rerun must not pay again."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(30)
    url = f"http://127.0.0.1:{listener.getsockname()[1]}"
    script = textwrap.dedent(
        """
        import json, sys
        from pathlib import Path
        import httpx
        from pydantic import SecretStr
        from audio_processor.asr.base import ASRRequest
        from audio_processor.asr.deepgram import DeepgramProvider
        from audio_processor.asr.raw_store import RawStore
        from audio_processor.asr.service import run_transcription
        from audio_processor.core.models import PreparedAudio

        audio, directory, url = sys.argv[1:]
        run_transcription(
            DeepgramProvider(
                SecretStr("k"), base_url=url, client=httpx.Client(trust_env=False)
            ),
            PreparedAudio(**json.loads(audio)),
            ASRRequest(),
            store=RawStore(Path(directory)),
        )
        """
    )
    arguments = [audio.model_dump_json(), str(store.directory), url]
    with listener:
        # The script and arguments are built above from test data only.
        worker = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", script, *arguments]
        )
        try:
            connection, _ = listener.accept()
            with connection:
                assert connection.recv(1024).startswith(b"POST /v1/listen?")
                worker.kill()
        finally:
            worker.kill()
            worker.wait(timeout=30)

    fake = support.Vendor(support.vendor_ok("deepgram"))
    error = fail("deepgram", audio, store, fake)

    assert error.error_code == ErrorCode.OUTCOME_UNKNOWN
    assert fake.requests == []
    record = json.loads((store.directory / "deepgram.call-started.json").read_text())
    assert record["started_at"]
