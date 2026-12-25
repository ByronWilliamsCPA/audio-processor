"""Where a callback may go, what it says and how it is configured."""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from audio_processor.core.config import Settings, parse_callback_hosts, settings
from audio_processor.core.exceptions import ErrorCode
from audio_processor.core.models import JobStatus
from audio_processor.core.redaction import configured_secrets
from audio_processor.services.callbacks import (
    CALLBACKS_DISABLED,
    URL_NOT_ALLOWED,
    CallbackRefusedError,
    callback_body,
    check_callback_url,
    contract_error_code,
)

pytestmark = pytest.mark.unit

_SECRET = "s3cret-for-callbacks-0001"  # pragma: allowlist secret
_ALLOWED = "ingest.example, 10.0.0.7:8443, [2001:db8::1], xn--bcher-kva.example"


@pytest.fixture(autouse=True)
def allow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow a few hosts over https."""
    monkeypatch.setattr(settings, "callback_allowed_hosts", _ALLOWED)
    monkeypatch.setattr(settings, "callback_secret", SecretStr(_SECRET))
    monkeypatch.setattr(settings, "callback_allow_http", False)


@pytest.mark.parametrize(
    "url",
    [
        "https://ingest.example/api/v1/jobs/1/status",
        "https://INGEST.example:443/x?token=1",
        "https://10.0.0.7:8443/x",
        "https://[2001:db8::1]/x",
        "https://b\u00fccher.example/x",
    ],
)
def test_allowed_urls_are_accepted(url: str) -> None:
    assert check_callback_url(url).scheme == "https"


@pytest.mark.security
@pytest.mark.parametrize(
    "url",
    [
        "http://ingest.example/x",
        "ftp://ingest.example/x",
        "//ingest.example/x",
        "ingest.example/x",
        "https://",
        "https://evil.example/x",
        "https://ingest.example.evil.example/x",
        "https://evil-ingest.example/x",
        "https://sub.ingest.example/x",
        "https://ingest.example./x",
        "https://ingest.example@evil.example/x",
        "https://evil.example/x?u=https://ingest.example",
        "https://evil.example#@ingest.example",
        "https://evil.example\\@ingest.example",
        "https://ingest.example\\@evil.example",
        "https://user:pw@ingest.example/x",  # pragma: allowlist secret
        "https://ingest.example:8443/x",
        "https://10.0.0.7/x",
        "https://10.0.0.7:443/x",
        "https://169.254.169.254/latest/meta-data",
        "https://127.0.0.1/x",
        "https://localhost/x",
        "https://[::1]/x",
        "https://ingest.example /x",
        "https://ingest.example/a b",
        "https://ingest.example/\r\nHost: evil.example",
        "https://ingest%2eexample/x",
        "https://ingest.example:99999/x",
        "https://ingest.example/" + "a" * 2048,
    ],
)
def test_every_other_url_is_refused_without_quoting_it(url: str) -> None:
    with pytest.raises(CallbackRefusedError) as refused:
        _ = check_callback_url(url)

    assert refused.value.error_code == URL_NOT_ALLOWED
    assert "evil" not in refused.value.message
    assert "latest" not in refused.value.message


def test_http_needs_the_operators_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "callback_allow_http", True)

    assert check_callback_url("http://ingest.example/x").scheme == "http"
    assert check_callback_url("http://ingest.example:80/x").scheme == "http"
    with pytest.raises(CallbackRefusedError):
        _ = check_callback_url("http://ingest.example:443/x")


def test_without_allowed_hosts_callbacks_are_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "callback_allowed_hosts", " , ")

    with pytest.raises(CallbackRefusedError, match="Callbacks are off") as refused:
        _ = check_callback_url("https://ingest.example/x")

    assert refused.value.error_code == CALLBACKS_DISABLED


@pytest.mark.parametrize(
    "value",
    [
        "https://ingest.example",
        "ingest.example/path",
        "*.example",
        "*",
        "user@ingest.example",
        "ingest example",
        "ingest.example:port",
        "ingest.example:70000",
        "a" * 70 + ".example",
        # Encoded one way here and another when sent: the first would allow
        # fass.example, a different domain, and refuse the one written.
        "fa\u00df.example",
        "ex\u200dample.example",
    ],
)
def test_a_host_list_that_cannot_be_read_stops_startup(value: str) -> None:
    with pytest.raises(ValidationError) as error:
        _ = Settings(callback_allowed_hosts=value, callback_secret=SecretStr(_SECRET))

    assert _SECRET not in str(error.value)


def test_hosts_are_read_with_their_ports() -> None:
    assert parse_callback_hosts("A.example:81, [::1], b.example,") == {
        ("a.example", 81),
        ("::1", None),
        ("b.example", None),
    }


@pytest.mark.security
@pytest.mark.parametrize(
    "secret",
    ["short", "has a space in it, here", "line\nbreak-and-more-text", "é" * 20],
)
def test_a_weak_or_unsendable_secret_stops_startup(secret: str) -> None:
    with pytest.raises(ValidationError, match="CALLBACK_SECRET") as error:
        _ = Settings(callback_secret=SecretStr(secret))

    assert secret not in str(error.value)


def test_allowed_hosts_need_a_secret() -> None:
    with pytest.raises(ValidationError, match="requires CALLBACK_SECRET"):
        _ = Settings(callback_allowed_hosts="ingest.example", callback_secret="  ")


def test_the_secret_is_redacted_like_the_vendor_keys() -> None:
    assert _SECRET in configured_secrets(settings)


@pytest.mark.parametrize(
    "address",
    [
        "ftp://a.example",
        "a.example",
        "https://u@a.example",
        "https://?x=1",
        "https://a.example?",
        "https://a.example#",
    ],
)
def test_a_public_base_url_must_be_a_plain_address(address: str) -> None:
    with pytest.raises(ValidationError, match="PUBLIC_BASE_URL"):
        _ = Settings(public_base_url=address)


@pytest.mark.parametrize(
    ("code", "deepgram", "elevenlabs"),
    [
        ("INVALID_FILE_TYPE", "INVALID_FILE_TYPE", "INVALID_FILE_TYPE"),
        ("FILE_TOO_LARGE", "FILE_TOO_LARGE", "FILE_TOO_LARGE"),
        ("FILE_TOO_SHORT", "FILE_TOO_SHORT", "FILE_TOO_SHORT"),
        ("QUALITY_TOO_LOW", "QUALITY_TOO_LOW", "QUALITY_TOO_LOW"),
        ("NO_SPEECH", "QUALITY_TOO_LOW", "QUALITY_TOO_LOW"),
        ("ASR_ERROR", "DEEPGRAM_ERROR", "ASR_ERROR"),
        ("ASR_AUTH_ERROR", "DEEPGRAM_ERROR", "ASR_ERROR"),
        ("TRANSCRIPT_PARSE_ERROR", "DEEPGRAM_ERROR", "ASR_ERROR"),
        ("ASR_TIMEOUT", "DEEPGRAM_TIMEOUT", "ASR_TIMEOUT"),
        ("ASR_NOT_CONFIGURED", "INTERNAL_ERROR", "INTERNAL_ERROR"),
        ("OUTCOME_UNKNOWN", "INTERNAL_ERROR", "INTERNAL_ERROR"),
        ("INTERNAL_ERROR", "INTERNAL_ERROR", "INTERNAL_ERROR"),
    ],
)
def test_failures_are_named_as_the_contract_names_them(
    code: str, deepgram: str, elevenlabs: str
) -> None:
    assert contract_error_code(code, "deepgram") == deepgram
    assert contract_error_code(code, "elevenlabs") == elevenlabs


def test_every_error_code_has_a_contract_name() -> None:
    for code in ErrorCode:
        assert contract_error_code(code, "deepgram")


def test_the_body_is_the_contracts(monkeypatch: pytest.MonkeyPatch) -> None:
    job_input = {"document_id": "d-1", "trace_id": "t-1", "provider": "deepgram"}

    body = callback_body("job-1", job_input, JobStatus.TRANSCRIBING, percent=40)

    assert list(body) == [
        "trace_id",
        "document_id",
        "state",
        "timestamp",
        "progress_pct",
        "error",
    ]
    assert (body["trace_id"], body["document_id"]) == ("t-1", "d-1")
    assert (body["state"], body["progress_pct"], body["error"]) == (
        "transcribing",
        40,
        None,
    )
    assert str(body["timestamp"]).endswith("Z")

    monkeypatch.setattr(settings, "public_base_url", "https://audio.example")
    done = callback_body("job-1", {}, JobStatus.COMPLETED, percent=100)

    assert done["output_uri"] == (
        "https://audio.example/api/v1/artifacts/job-1/TranscriptMetadata.json"
    )
    # A job stored without identifiers is named by its own.
    assert done["document_id"] == done["trace_id"] == "job-1"


def test_the_output_uri_is_a_path_without_a_public_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "public_base_url", "")

    done = callback_body("job-1", {}, JobStatus.COMPLETED, percent=100)

    assert done["output_uri"] == "/api/v1/artifacts/job-1/TranscriptMetadata.json"


def test_a_failure_carries_both_codes_and_the_message() -> None:
    body = callback_body(
        "job-1",
        {"provider": "deepgram"},
        JobStatus.FAILED,
        percent=100,
        error_code="ASR_TIMEOUT",
        message="deepgram did not answer in time",
    )

    assert body["error"] == {
        "code": "DEEPGRAM_TIMEOUT",
        "message": "deepgram did not answer in time",
        "details": {"service_code": "ASR_TIMEOUT"},
    }
