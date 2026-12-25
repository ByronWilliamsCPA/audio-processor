"""Speech-to-text providers behind one vendor-neutral interface."""

from __future__ import annotations

from audio_processor.asr.base import (
    ASRProvider,
    ASRRequest,
    RawTranscription,
    TranscriptionOutcome,
)

__all__ = [
    "ASRProvider",
    "ASRRequest",
    "RawTranscription",
    "TranscriptionOutcome",
]
