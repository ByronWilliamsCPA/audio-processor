"""Tests for how failed requests are sorted, and for keeping the key out of them.

Each row drives a real provider through ``httpx`` and checks that exactly one
request was made. The last tests use real sockets on localhost.
"""

from __future__ import annotations

import logging
import pickle
import socket
import threading
import traceback
from contextlib import contextmanager, suppress
from datetime import UTC, datetime

import httpx
import pytest

from audio_processor.asr.base import ASRRequest
from audio_processor.asr.http import (
    ASRRequestError,
    audio_content_type,
    parse_retry_after,
)
from audio_processor.asr.utterances import TranscriptParseError
from audio_processor.core.exceptions import ErrorCode
from tests.fixtures.asr import support

# failure -> (error code, transient, may have been billed)
TRANSPORT_FAILURES = {
    httpx.ConnectError: (ErrorCode.ASR_ERROR, True, False),
    httpx.ConnectTimeout: (ErrorCode.ASR_TIMEOUT, True, False),
    httpx.PoolTimeout: (ErrorCode.ASR_ERROR, False, False),
    httpx.ProxyError: (ErrorCode.ASR_ERROR, False, False),
    httpx.UnsupportedProtocol: (ErrorCode.ASR_ERROR, False, False),
    httpx.ReadTimeout: (ErrorCode.ASR_TIMEOUT, False, True),
    httpx.WriteTimeout: (ErrorCode.ASR_TIMEOUT, False, True),
    httpx.ReadError: (ErrorCode.ASR_ERROR, False, True),
    httpx.WriteError: (ErrorCode.ASR_ERROR, False, True),
    httpx.RemoteProtocolError: (ErrorCode.ASR_ERROR, False, True),
    httpx.LocalProtocolError: (ErrorCode.ASR_ERROR, False, True),
    httpx.DecodingError: (ErrorCode.ASR_ERROR, False, True),
    OSError: (ErrorCode.ASR_ERROR, False, True),
}

# status -> (error code, {vendor: (transient, may have been billed)})
_REFUSED = {"deepgram": (False, False), "elevenlabs": (False, False)}
_UNKNOWN = {"deepgram": (False, True), "elevenlabs": (False, True)}
_DEEPGRAM_ONLY = {"deepgram": (True, False), "elevenlabs": (False, True)}
STATUS_FAILURES = {
    307: (ErrorCode.ASR_ERROR, _REFUSED),
    400: (ErrorCode.ASR_ERROR, _REFUSED),
    401: (ErrorCode.ASR_AUTH_ERROR, _REFUSED),
    402: (ErrorCode.ASR_ERROR, _REFUSED),
    403: (ErrorCode.ASR_AUTH_ERROR, _REFUSED),
    404: (ErrorCode.ASR_ERROR, _REFUSED),
    408: (ErrorCode.ASR_ERROR, _REFUSED),
    413: (ErrorCode.ASR_ERROR, _REFUSED),
    422: (ErrorCode.ASR_ERROR, _REFUSED),
    429: (ErrorCode.ASR_ERROR, dict.fromkeys(support.VENDORS, (True, False))),
    500: (ErrorCode.ASR_ERROR, _DEEPGRAM_ONLY),
    501: (ErrorCode.ASR_ERROR, _UNKNOWN),
    502: (ErrorCode.ASR_ERROR, _DEEPGRAM_ONLY),
    503: (ErrorCode.ASR_ERROR, _DEEPGRAM_ONLY),
    504: (ErrorCode.ASR_TIMEOUT, _UNKNOWN),
}


@pytest.fixture
def audio(tmp_path):
    return support.make_audio(tmp_path)


def failure_of(vendor, audio, fake):
    provider = support.make_provider(vendor, fake)
    with pytest.raises(ASRRequestError) as error:
        provider.transcribe(audio, ASRRequest())
    return error.value


def assert_holds_no_key(error, logged):
    """The key is absent from everything a caller or a log could show."""
    rendered = "".join(
        traceback.TracebackException.from_exception(error, capture_locals=True).format()
    )
    for text in (str(error), repr(error), str(error.to_dict()), rendered, logged):
        assert support.SENTINEL_KEY not in text
    assert error.__context__ is None
    assert error.__cause__ is None


@pytest.mark.parametrize("vendor", support.VENDORS)
@pytest.mark.parametrize("failure", list(TRANSPORT_FAILURES), ids=lambda f: f.__name__)
def test_transport_failure(vendor, failure, audio, caplog):
    caplog.set_level(logging.DEBUG)
    fake = support.Vendor(failure)

    error = failure_of(vendor, audio, fake)

    code, transient, billed = TRANSPORT_FAILURES[failure]
    assert (error.error_code, error.transient, error.may_have_billed) == (
        code,
        transient,
        billed,
    )
    assert error.details == {"service_name": vendor}
    assert failure.__name__ in error.message
    assert len(fake.requests) == 1
    assert "asr_request_failed" in caplog.text
    assert_holds_no_key(error, caplog.text)


@pytest.mark.parametrize("vendor", support.VENDORS)
@pytest.mark.parametrize("status", list(STATUS_FAILURES))
def test_status_failure(vendor, status, audio, caplog):
    caplog.set_level(logging.DEBUG)
    # A hostile body that echoes the key back, as a proxy error page might.
    body = {
        "err_code": "SOME_CODE",
        "err_msg": f"Authorization: Token {support.SENTINEL_KEY}",
        "key": support.SENTINEL_KEY,
    }
    fake = support.Vendor(httpx.Response(status, json=body))

    error = failure_of(vendor, audio, fake)

    code, by_vendor = STATUS_FAILURES[status]
    assert (error.error_code, error.transient, error.may_have_billed) == (
        code,
        *by_vendor[vendor],
    )
    assert error.details == {"service_name": vendor, "status_code": status}
    assert f"HTTP {status} (SOME_CODE)" in error.message
    assert "Authorization" not in error.message
    assert len(fake.requests) == 1
    assert "asr_request_rejected" in caplog.text
    assert_holds_no_key(error, caplog.text)


@pytest.mark.parametrize("vendor", support.VENDORS)
@pytest.mark.parametrize(
    "content",
    [
        b'{"err_code": "Bad Request", "err_msg": "Unknown term: Hortense Oakhurst"}',
        b"<html>Bad Request. Unknown term: Hortense Oakhurst</html>",
    ],
    ids=["json", "page"],
)
def test_the_error_body_stays_out_of_the_logs(vendor, content, audio, caplog):
    """A vendor's message can quote what was sent, such as names in key terms."""
    caplog.set_level(logging.DEBUG)
    fake = support.Vendor(httpx.Response(400, content=content))

    failure_of(vendor, audio, fake)

    assert "asr_request_rejected" in caplog.text
    assert "Hortense" not in caplog.text
    assert "Unknown term" not in caplog.text


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (
            b'{"detail": {"status": "quota_exceeded", "message": "no"}}',
            "quota_exceeded",
        ),
        (b'{"detail": {"code": "rate_limit_exceeded"}}', "rate_limit_exceeded"),
        (b'{"error_code": "Service Unavailable"}', "Service Unavailable"),
        (b'{"category": "INVALID_JSON"}', "INVALID_JSON"),
        (b'{"detail": [{"loc": ["body"], "msg": "bad"}]}', ""),
        (b'{"err_code": "<script>alert(1)</script>"}', "scriptalert1script"),
        (b"<html>Bad gateway</html>", ""),
        (b"[1, 2]", ""),
        (b"", ""),
    ],
)
def test_vendor_code_in_the_message(audio, content, code):
    fake = support.Vendor(httpx.Response(400, content=content))

    error = failure_of("elevenlabs", audio, fake)

    suffix = f" ({code})" if code else ""
    assert error.message == f"ElevenLabs returned HTTP 400{suffix}"


@pytest.mark.parametrize("vendor", support.VENDORS)
def test_a_redirect_is_not_followed(vendor, audio):
    # Following it would send the audio, and a custom key header, elsewhere.
    moved = httpx.Response(307, headers={"Location": "https://elsewhere.example/x"})
    fake = support.Vendor(moved, support.vendor_ok(vendor))

    error = failure_of(vendor, audio, fake)

    assert error.details["status_code"] == 307
    assert len(fake.requests) == 1


def test_retry_after_is_carried_on_the_error(audio):
    fake = support.Vendor(httpx.Response(429, headers={"Retry-After": "12"}))

    assert failure_of("deepgram", audio, fake).retry_after_seconds == 12.0


@pytest.mark.parametrize(
    "error",
    [
        ASRRequestError(
            "Deepgram returned HTTP 429",
            vendor="deepgram",
            status_code=429,
            transient=True,
            retry_after_seconds=7.0,
        ),
        TranscriptParseError("elevenlabs", "the body is not JSON"),
    ],
    ids=["request", "parse"],
)
def test_errors_survive_pickling(error):
    """arq pickles the exception a job raises; reading it back must work."""
    # The bytes come from the line itself, so loading them is safe.
    copy = pickle.loads(pickle.dumps(error))  # noqa: S301

    assert type(copy) is type(error)
    assert str(copy) == str(error)
    assert copy.to_dict() == error.to_dict()
    assert vars(copy) == vars(error)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (None, None),
        ("", None),
        ("7", 7.0),
        (" 2.5 ", 2.5),
        ("-3", None),
        ("soon", None),
        ("Fri, 25 Dec 2026 12:00:30 GMT", 30.0),
        ("Fri, 25 Dec 2026 12:00:30 -0000", 30.0),
        ("Fri, 25 Dec 2026 11:00:00 GMT", 0.0),
    ],
)
def test_parse_retry_after(value, seconds):
    now = datetime(2026, 12, 25, 12, tzinfo=UTC)

    assert parse_retry_after(value, now=now) == seconds


def test_missing_audio_file_sends_nothing(audio):
    audio.path.unlink()
    fake = support.Vendor(support.vendor_ok("deepgram"))

    error = failure_of("deepgram", audio, fake)

    assert error.error_code == ErrorCode.INTERNAL_ERROR
    assert error.may_have_billed is False
    assert fake.requests == []


def test_content_type_from_the_suffix(tmp_path):
    assert audio_content_type(tmp_path / "a.FLAC") == "audio/flac"
    assert audio_content_type(tmp_path / "a.mp3") == "audio/mpeg"
    assert audio_content_type(tmp_path / "a.bin") == "application/octet-stream"


def test_unusable_proxy_setting_sends_nothing(audio, monkeypatch):
    monkeypatch.setenv("ALL_PROXY", "nonsense://proxy")
    monkeypatch.setenv("HTTPS_PROXY", "nonsense://proxy")
    provider = support.make_provider("deepgram")

    with pytest.raises(ASRRequestError) as error:
        provider.transcribe(audio, ASRRequest())

    assert error.value.may_have_billed is False
    assert error.value.error_code == ErrorCode.INTERNAL_ERROR


# --------------------------------------------------------------------------
# Real sockets
# --------------------------------------------------------------------------


@contextmanager
def server(handle):
    """Accept connections on localhost and give each one to ``handle``."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(5)
    accepted = []

    def serve():
        try:
            while True:
                connection, _ = listener.accept()
                accepted.append(connection)
                handle(connection)
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}", accepted
    finally:
        # shutdown wakes the blocked accept; close alone does not on Linux.
        with suppress(OSError):
            listener.shutdown(socket.SHUT_RDWR)
        listener.close()
        for connection in accepted:
            connection.close()
        thread.join(timeout=5)


def read_request(connection):
    """Read one request with a Content-Length body."""
    data = b""
    while b"\r\n\r\n" not in data:
        data += connection.recv(65536)
    head, _, body = data.partition(b"\r\n\r\n")
    headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n")[1:])
    lowered = {name.lower(): value for name, value in headers.items()}
    while len(body) < int(lowered["content-length"]):
        body += connection.recv(65536)
    return head.decode().split("\r\n")[0], lowered, body


def real_failure(vendor, url, audio, timeout=5.0):
    with httpx.Client(trust_env=False) as client:
        provider = support.make_provider(
            vendor, client=client, base_url=url, timeout_seconds=timeout
        )
        with pytest.raises(ASRRequestError) as error:
            provider.transcribe(audio, ASRRequest())
    return error.value


@pytest.mark.parametrize("vendor", support.VENDORS)
def test_real_read_timeout(vendor, audio, caplog):
    with server(read_request) as (url, accepted):
        error = real_failure(vendor, url, audio, timeout=0.2)

    assert (error.error_code, error.transient, error.may_have_billed) == (
        ErrorCode.ASR_TIMEOUT,
        False,
        True,
    )
    assert "ReadTimeout" in error.message
    assert len(accepted) == 1
    assert_holds_no_key(error, caplog.text)


def test_real_refused_connection(audio):
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()

    error = real_failure("deepgram", f"http://127.0.0.1:{port}", audio)

    assert (error.transient, error.may_have_billed) == (True, False)
    assert "ConnectError" in error.message


def test_real_dropped_connection(audio):
    def hang_up(connection):
        read_request(connection)
        connection.close()

    with server(hang_up) as (url, accepted):
        error = real_failure("deepgram", url, audio)

    assert (error.transient, error.may_have_billed) == (False, True)
    assert len(accepted) == 1


def test_provider_opens_its_own_client(audio, monkeypatch):
    """Without an injected client the request still goes out complete."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    seen = []

    def answer(connection):
        seen.append(read_request(connection))
        body = support.fixture_bytes("deepgram_nova3.json")
        connection.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"dg-request-id: r-1\r\nConnection: close\r\n"
            b"Content-Length: %d\r\n\r\n%s" % (len(body), body)
        )
        connection.close()

    with server(answer) as (url, _):
        provider = support.make_provider("deepgram", base_url=url)
        raw = provider.transcribe(audio, ASRRequest())

    ((line, headers, body),) = seen
    assert line.startswith("POST /v1/listen?model=nova-3&")
    assert headers["authorization"] == f"Token {support.SENTINEL_KEY}"
    assert body == audio.path.read_bytes()
    assert raw.request_id == "r-1"
