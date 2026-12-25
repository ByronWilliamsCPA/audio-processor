"""Remove credentials from text before it is logged or stored."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from pydantic import SecretStr

if TYPE_CHECKING:
    from audio_processor.core.config import Settings

REDACTED: Final = "[REDACTED]"

# A shorter value would be cut out of ordinary words.
_MIN_SECRET_CHARS: Final = 4

_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    # Authorization schemes: "Token abc123", "Bearer abc123", "Basic abc123"
    re.compile(r"(?i)\b(token|bearer|basic)(\s+)[A-Za-z0-9._~+/=-]{8,}"),
    # Header or query style: "xi-api-key: abc", "api_key=abc"
    re.compile(
        r"(?i)\b(xi-api-key|x-api-key|api[_-]?key|authorization|password|secret)"
        r"([\"']?\s*[:=]\s*[\"']?)[^\s\"',;&}]+"
    ),
    # Credentials inside a URL: "redis://user:password@host"  # pragma: allowlist secret
    # #CRITICAL: timing: every log line is redacted on the event loop, and some
    # hold text a caller chose, such as the request path. The pattern starts at
    # "://", not at the scheme: searching for a scheme first rescans the rest of
    # the text from every word, which takes seconds for one long URL.
    # #VERIFY: tests/unit/test_redaction.py times long inputs.
    re.compile(r"(://)()[^/\s:@]*:[^/\s@]+(?=@)"),
)


def redact(text: str, *secrets: str | SecretStr | None, limit: int | None = 300) -> str:
    """Remove known secrets and credential-shaped values, then truncate.

    Args:
        text (str): Text that may be logged, stored or returned to a caller.
        *secrets (str | SecretStr | None): Exact values that must not appear.
        limit (int | None): Longest result to return, or None to keep it all.

    Returns:
        str: Safe text no longer than ``limit`` characters.
    """
    for secret in secrets:
        value = secret.get_secret_value() if isinstance(secret, SecretStr) else secret
        if value:
            text = text.replace(value, REDACTED)
    for pattern in _PATTERNS:
        text = pattern.sub(rf"\1\2{REDACTED}", text)
    if limit is not None and len(text) > limit:
        text = f"{text[: max(limit - 3, 0)]}..."
    return text


def configured_secrets(settings: Settings) -> list[str]:
    """List the credential values this process has been given.

    Args:
        settings (Settings): Application settings.

    Returns:
        list[str]: Vendor API keys, accepted API keys, the callback secret and
        the Redis password.
    """
    keys = (
        settings.deepgram_api_key,
        settings.elevenlabs_api_key,
        settings.callback_secret,
    )
    values = [key.get_secret_value() for key in keys if key is not None]
    values += settings.api_key_set
    values.append(urlsplit(settings.redis_url).password or "")
    return [value for value in values if len(value) >= _MIN_SECRET_CHARS]
