"""A bad configuration must not print what it was given, keys included."""

from __future__ import annotations

import traceback

import pytest
from pydantic import ValidationError

from audio_processor.core.config import Settings

_VENDOR_KEY = "vendor-canary-0123456789"  # pragma: allowlist secret
_CLIENT_KEY = "client-canary-9876543210"  # pragma: allowlist secret


@pytest.mark.parametrize(
    "broken",
    [
        {"AUTH_REQUIRED": "true", "API_KEYS": ""},
        {"ENQUEUE_ENABLED": "true", "JOB_STORE_BACKEND": "memory"},
        {"LOG_LEVEL": "LOUD"},
    ],
    ids=["auth-without-keys", "enqueue-without-redis", "bad-field"],
)
def test_a_configuration_error_shows_no_input(
    monkeypatch: pytest.MonkeyPatch, broken: dict[str, str]
) -> None:
    monkeypatch.setenv("DEEPGRAM_API_KEY", _VENDOR_KEY)
    monkeypatch.setenv("API_KEYS", _CLIENT_KEY)
    for name, value in broken.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError) as caught:
        _ = Settings()

    # What an uncaught error prints when the API or the worker fails to start.
    shown = "".join(traceback.format_exception(caught.value))
    assert "input_value" not in shown
    assert _VENDOR_KEY not in shown
    assert _CLIENT_KEY not in shown


@pytest.mark.parametrize("reserved", ["/", "#", "?", "["])
def test_a_password_that_breaks_the_redis_url_is_not_printed(
    monkeypatch: pytest.MonkeyPatch, reserved: str
) -> None:
    """Left unencoded, the queue library quotes a piece of it as a bad port."""
    url = f"redis://:secret01{reserved}secret02@localhost:6379/0"  # pragma: allowlist secret
    monkeypatch.setenv("REDIS_URL", url)

    with pytest.raises(ValidationError) as caught:
        _ = Settings()

    shown = "".join(traceback.format_exception(caught.value))
    assert "secret0" not in shown
    assert "percent-encode" in shown


@pytest.mark.parametrize(
    "url",
    [
        "redis://localhost:6379/0",
        "redis://:p%23w%2F@redis:6379/1",  # pragma: allowlist secret
        "rediss://user:pw@host:6380?db=2",  # pragma: allowlist secret
        "unix:///run/redis@1.sock",
    ],
)
def test_usual_redis_urls_are_accepted(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("REDIS_URL", url)

    assert Settings().redis_url == url
