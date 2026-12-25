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
        return DeepgramProvider(
            _usable_key(settings.deepgram_api_key, chosen, "DEEPGRAM_API_KEY"),
            model=settings.deepgram_model,
            base_url=settings.deepgram_base_url,
            mip_opt_out=settings.deepgram_mip_opt_out,
            timeout_seconds=settings.asr_timeout_seconds,
            client=client,
        )
    if chosen == "elevenlabs":
        return ElevenLabsProvider(
            _usable_key(settings.elevenlabs_api_key, chosen, "ELEVENLABS_API_KEY"),
            model=settings.elevenlabs_model,
            base_url=settings.elevenlabs_base_url,
            timeout_seconds=settings.asr_timeout_seconds,
            client=client,
        )
    msg = f"Unknown speech-to-text provider; use one of {', '.join(PROVIDER_NAMES)}"
    raise ValidationError(msg, field="provider", value=name)


def _usable_key(secret: SecretStr | None, vendor: str, variable: str) -> SecretStr:
    """Check that a key can be sent at all.

    Args:
        secret (SecretStr | None): Configured key.
        vendor (str): Vendor name.
        variable (str): Environment variable that should hold it.

    Returns:
        SecretStr: The key without surrounding whitespace.

    Raises:
        TranscriptionError: With ``ASR_NOT_CONFIGURED``.
    """
    value = secret.get_secret_value().strip() if secret else ""
    if not value or _PLACEHOLDER.fullmatch(value):
        msg = f"No {vendor} API key is configured; set {variable}"
    elif not (value.isascii() and value.isprintable()) or " " in value:
        msg = f"{variable} holds spaces or characters that no API key contains"
    else:
        return SecretStr(value)
    raise TranscriptionError(
        msg, service_name=vendor, error_code=ErrorCode.ASR_NOT_CONFIGURED
    )
