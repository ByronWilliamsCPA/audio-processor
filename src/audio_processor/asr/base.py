"""Vendor-neutral interface for speech-to-text providers.

A provider does two separate things. ``transcribe`` makes exactly one HTTP
request and returns the vendor's response untouched, so it can be saved before
anything reads it. ``parse`` turns those bytes into a ``TranscriptionResult``
without any network access, so a parsing fix never needs a second billed call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from datetime import datetime
    from decimal import Decimal

    from audio_processor.core.models import PreparedAudio, TranscriptionResult

# A request parameter is one value or, for repeated parameters, a list.
RequestParams = dict[str, str | list[str]]

# What a caller may give as a recording's language: a tag such as en or pt-BR, or
# multi for detection. The value is sent to the vendor as it is.
LANGUAGE_PATTERN: Final = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*|multi")


@dataclass(frozen=True, slots=True)
class ASRRequest:
    """What the caller wants from a transcription.

    Attributes:
        language (str): Language code of the recording.
        diarize (bool): Whether to label speakers.
        summarize (bool): Whether to ask the vendor for a summary.
        keyterms (tuple[str, ...]): Names and terms the vendor should expect.
    """

    language: str = "en"
    diarize: bool = True
    summarize: bool = False
    keyterms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RawTranscription:
    """A vendor response exactly as received, plus how it was obtained.

    Attributes:
        provider (str): Vendor name.
        model (str): Model requested.
        body (bytes): Response body, unmodified.
        request_params (RequestParams): Parameters sent, without credentials.
        audio_sha256 (str): Hex digest of the audio that was sent.
        received_at (datetime): When the response arrived (UTC).
        elapsed_seconds (float): Duration of the request.
        vendor_cost_usd (Decimal | None): Cost reported by the vendor, if any.
        request_id (str | None): Vendor's request identifier, if any.
    """

    provider: str
    model: str
    body: bytes
    request_params: RequestParams
    audio_sha256: str
    received_at: datetime
    elapsed_seconds: float
    vendor_cost_usd: Decimal | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class TranscriptionOutcome:
    """A parsed transcript and the raw response it came from.

    Attributes:
        result (TranscriptionResult): Parsed transcript.
        raw (RawTranscription): Saved vendor response.
        reused (bool): True when a saved response was used and nothing was sent.
        attempts (int): Requests sent to the vendor for this outcome.
    """

    result: TranscriptionResult
    raw: RawTranscription
    reused: bool
    attempts: int


class ASRProvider(Protocol):
    """One speech-to-text vendor."""

    @property
    def name(self) -> str:
        """Vendor name used in settings, file names and metadata.

        Returns:
            str: For example ``deepgram``.
        """
        ...

    @property
    def model(self) -> str:
        """Model this provider instance requests.

        Returns:
            str: For example ``nova-3``.
        """
        ...

    def request_params(self, request: ASRRequest) -> RequestParams:
        """List the parameters ``transcribe`` would send.

        Args:
            request (ASRRequest): What the caller wants.

        Returns:
            RequestParams: Parameters without credentials or audio.
        """
        ...

    def transcribe(self, audio: PreparedAudio, request: ASRRequest) -> RawTranscription:
        """Send the audio to the vendor in exactly one HTTP request.

        Args:
            audio (PreparedAudio): File to send.
            request (ASRRequest): What the caller wants.

        Returns:
            RawTranscription: The untouched response.
        """
        ...

    def parse(self, raw: RawTranscription, request: ASRRequest) -> TranscriptionResult:
        """Read a saved response. Makes no network calls.

        Args:
            raw (RawTranscription): Saved vendor response.
            request (ASRRequest): What the caller wanted.

        Returns:
            TranscriptionResult: Parsed transcript.
        """
        ...

    def estimate_cost(self, duration_seconds: float, request: ASRRequest) -> Decimal:
        """Estimate the list price of a transcription.

        Args:
            duration_seconds (float): Audio duration.
            request (ASRRequest): What the caller wants.

        Returns:
            Decimal: Estimated cost in US dollars.
        """
        ...
