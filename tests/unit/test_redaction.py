"""Tests for credential redaction."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from audio_processor.core.redaction import REDACTED, redact


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Authorization: Token abcdef0123456789", "abcdef0123456789"),
        ("header Bearer eyJhbGciOi.payload.signature", "eyJhbGciOi"),
        ("{'xi-api-key': 'sk_0123456789abcdef'}", "sk_0123456789abcdef"),
        ("https://host/path?api_key=abc123def456&x=1", "abc123def456"),
        ("redis://worker:hunter2secret@redis:6379/0", "hunter2secret"),
    ],
)
def test_credential_shapes_are_removed(text: str, secret: str) -> None:
    """Common ways a credential reaches an error message are covered."""
    cleaned = redact(text)
    assert secret not in cleaned
    assert REDACTED in cleaned


def test_known_secret_is_removed_wherever_it_appears() -> None:
    """An exact configured key is removed even without a recognisable label."""
    key = SecretStr("plainvalue987")
    assert (
        redact("failed for plainvalue987 again", key) == f"failed for {REDACTED} again"
    )


def test_missing_secrets_are_ignored() -> None:
    """Unset or empty keys do not change the text."""
    assert redact("nothing to hide", None, "", SecretStr("")) == "nothing to hide"


def test_long_text_is_truncated() -> None:
    """A vendor error body cannot fill a job record."""
    assert len(redact("x" * 5000, limit=100)) == 100
