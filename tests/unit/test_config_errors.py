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
