"""Remove credentials from text before it is logged or stored."""

from __future__ import annotations

import re
from typing import Final

from pydantic import SecretStr

REDACTED: Final = "[REDACTED]"

_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    # Authorization schemes: "Token abc123", "Bearer abc123", "Basic abc123"
    re.compile(r"(?i)\b(token|bearer|basic)(\s+)[A-Za-z0-9._~+/=-]{8,}"),
    # Header or query style: "xi-api-key: abc", "api_key=abc"
    re.compile(
        r"(?i)\b(xi-api-key|x-api-key|api[_-]?key|authorization|password|secret)"
        r"([\"']?\s*[:=]\s*[\"']?)[^\s\"',;&}]+"
    ),
    # Credentials inside a URL: "redis://user:password@host"
    re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)()[^/\s:@]*:[^/\s@]+(?=@)"),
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
