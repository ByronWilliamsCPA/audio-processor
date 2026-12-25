"""Build the speech-to-text provider a job asks for."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from pydantic import SecretStr

from audio_processor.asr.deepgram import DeepgramProvider
from audio_processor.asr.elevenlabs import ElevenLabsProvider
from audio_processor.core.exceptions import (
    ErrorCode,
    TranscriptionError,
    ValidationError,
)

if TYPE_CHECKING:
    import httpx

    from audio_processor.asr.base import ASRProvider
    from audio_processor.core.config import Settings

PROVIDER_NAMES: Final = ("deepgram", "elevenlabs")

# Values copied from example files are not keys.
_PLACEHOLDER: Final = re.compile(
    r"your[-_ ].*|<.*>|change[-_]?me|replace[-_]?me|x{3,}", re.IGNORECASE
)


def create_provider(
    settings: Settings,
    name: str | None = None,
    *,
    client: httpx.Client | None = None,
) -> ASRProvider:
    """Create a configured provider.

    Args:
        settings (Settings): Application settings.
        name (str | None): ``deepgram`` or ``elevenlabs``; None uses
            ``settings.asr_provider``. There is no fallback to the other vendor.
        client (httpx.Client | None): HTTP client; None opens one per call.

    Returns:
        ASRProvider: Ready to use.

    Raises:
        ValidationError: If the name is not a known provider.
        TranscriptionError: With ``ASR_NOT_CONFIGURED`` if the key is missing
            or is not a usable value.
    """
    chosen = (name or settings.asr_provider).strip().lower()
    if chosen == "deepgram":
        secret, variable = settings.deepgram_api_key, "DEEPGRAM_API_KEY"
    elif chosen == "elevenlabs":
        secret, variable = settings.elevenlabs_api_key, "ELEVENLABS_API_KEY"
    else:
        msg = f"Unknown speech-to-text provider; use one of {', '.join(PROVIDER_NAMES)}"
        raise ValidationError(msg, field="provider", value=name)

    key = secret.get_secret_value().strip() if secret else ""
    problem = _key_problem(key, vendor=chosen, variable=variable)
    if problem:
        raise TranscriptionError(
            problem, service_name=chosen, error_code=ErrorCode.ASR_NOT_CONFIGURED
        )
    if chosen == "deepgram":
        return DeepgramProvider(
            SecretStr(key),
            model=settings.deepgram_model,
            base_url=settings.deepgram_base_url,
            mip_opt_out=settings.deepgram_mip_opt_out,
            timeout_seconds=settings.asr_timeout_seconds,
            client=client,
        )
    return ElevenLabsProvider(
        SecretStr(key),
        model=settings.elevenlabs_model,
        base_url=settings.elevenlabs_base_url,
        timeout_seconds=settings.asr_timeout_seconds,
        client=client,
    )


def _key_problem(key: str, *, vendor: str, variable: str) -> str | None:
    """Say why a key cannot be used.

    Args:
        key (str): Configured key without surrounding whitespace.
        vendor (str): Vendor name.
        variable (str): Environment variable that should hold it.

    Returns:
        str | None: Message without the key, or None if it can be sent.
    """
    if not key or _PLACEHOLDER.fullmatch(key):
        return f"No {vendor} API key is configured; set {variable}"
    if not (key.isascii() and key.isprintable()) or " " in key:
        return f"{variable} holds spaces or characters that no API key contains"
    return None
