"""Builders of transcripts and job facts for the output tests.

The utterances are built from the real models, so a change to their shape
breaks these tests instead of hiding behind a mock.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from audio_processor.core.models import (
    ArtifactContext,
    AudioQualityMetrics,
    QualityLevel,
    Speaker,
    TranscriptionMetadata,
    TranscriptionResult,
    Utterance,
    UtteranceKind,
    Word,
    speaker_label,
    utterance_id,
)

JOB_ID = "3b0c6f2e-9a2b-4a6a-9a55-3f4f4d9b1c10"


def make_words(
    text: str,
    start: float,
    end: float,
    speaker: str | None = "speaker_0",
    confidence: float | list[float | None] | None = 0.97,
) -> tuple[Word, ...]:
    """Spread the words of a sentence evenly over a time span."""
    tokens = text.split()
    step = (end - start) / len(tokens)
    values = confidence if isinstance(confidence, list) else [confidence] * len(tokens)
    return tuple(
        Word(
            word=token.strip('.,?!"').lower() or token,
            punctuated_word=token,
            start=round(start + i * step, 3),
            end=round(start + (i + 1) * step, 3),
            confidence=values[i],
            speaker=speaker,
        )
        for i, token in enumerate(tokens)
    )


def make_utterance(
    number: int,
    text: str,
    start: float,
    end: float,
    speaker: str | None = "speaker_0",
    confidence: float | list[float | None] | None = 0.97,
    kind: UtteranceKind = UtteranceKind.SPEECH,
) -> Utterance:
    """Build an utterance with evenly timed words (none for a sound)."""
    speech = kind is UtteranceKind.SPEECH and bool(text.split())
    words = make_words(text, start, end, speaker, confidence) if speech else ()
    known = [w.confidence for w in words if w.confidence is not None]
    return Utterance(
        id=utterance_id(number),
        speaker=speaker,
        start=start,
        end=end,
        text=text,
        confidence=sum(known) / len(known) if known else None,
        words=words,
        kind=kind,
    )


def make_unspaced_utterance(
    sentence: str,
    seconds_per_word: float = 0.6,
    doubtful: int | None = None,
    confidence: float = 0.97,
) -> Utterance:
    """Build speech written without spaces, one word for every two characters."""
    tokens = [sentence[i : i + 2] for i in range(0, len(sentence), 2)]
    words = tuple(
        Word(
            word=token,
            punctuated_word=token,
            start=round(i * seconds_per_word, 3),
            end=round((i + 1) * seconds_per_word, 3),
            confidence=0.2 if i == doubtful else confidence,
            speaker="speaker_0",
        )
        for i, token in enumerate(tokens)
    )
    return Utterance(
        id=utterance_id(1),
        speaker="speaker_0",
        start=0.0,
        end=words[-1].end,
        text="".join(tokens),
        confidence=0.9,
        words=words,
    )


def make_result(
    *utterances: Utterance,
    provider: str = "deepgram",
    model: str = "nova-3",
    language: str = "en",
    summary: str | None = None,
    transcript: str | None = None,
) -> TranscriptionResult:
    """Wrap utterances in a transcription result, as a parser would."""
    words = tuple(w for u in utterances for w in u.words)
    identifiers = dict.fromkeys(u.speaker for u in utterances if u.speaker)
    speakers = tuple(
        Speaker(
            id=identifier,
            label=speaker_label(identifier),
            total_duration=sum(
                u.duration for u in utterances if u.speaker == identifier
            ),
            utterance_count=sum(u.speaker == identifier for u in utterances),
        )
        for identifier in identifiers
    )
    known = [w.confidence for w in words if w.confidence is not None]
    return TranscriptionResult(
        transcript=(
            " ".join(u.text for u in utterances if u.kind is UtteranceKind.SPEECH)
            if transcript is None
            else transcript
        ),
        utterances=utterances,
        speakers=speakers,
        words=words,
        summary=summary,
        metadata=TranscriptionMetadata(
            duration_seconds=max((u.end for u in utterances), default=0.0),
            word_count=len(words),
            confidence_mean=sum(known) / len(known) if known else None,
            confidence_min=min(known, default=None),
            provider=provider,
            model=model,
            language=language,
            processing_time_seconds=4.2,
        ),
    )


def make_context(**changes: Any) -> ArtifactContext:
    """Job facts with a fixed time, so that output is repeatable."""
    facts: dict[str, Any] = {
        "job_id": JOB_ID,
        "source_filename": "meeting.mp3",
        "source_sha256": "a" * 64,
        "audio_sha256": "b" * 64,
        "audio_duration_seconds": 90.0,
        "created_at": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    }
    facts.update(changes)
    return ArtifactContext(**facts)


def make_quality(**changes: Any) -> AudioQualityMetrics:
    """Quality measurements of the prepared audio."""
    facts: dict[str, Any] = {
        "snr_db": 31.5,
        "silence_ratio": 0.1,
        "clipping_ratio": 0.0,
        "peak_amplitude": 0.9,
        "rms_level_db": -20.0,
        "duration_seconds": 90.0,
        "sample_rate": 16000,
        "channels": 1,
        "quality_score": 0.9,
        "quality_level": QualityLevel.GOOD,
        "warnings": (),
    }
    facts.update(changes)
    return AudioQualityMetrics(**facts)


def meeting(**changes: Any) -> TranscriptionResult:
    """A short two-person meeting with one low-confidence name."""
    return make_result(
        make_utterance(1, "Good morning. I call the meeting to order.", 0.0, 4.0),
        make_utterance(2, "Our first item is the annual review.", 4.5, 8.0),
        make_utterance(
            3,
            "The fund returned 4.7% net of fees.",
            9.0,
            13.0,
            speaker="speaker_1",
            confidence=[0.99, 0.99, 0.99, 0.98, 0.99, 0.99, 0.99],
        ),
        make_utterance(
            4,
            "Thank you, Commissioner Okonkwo.",
            14.0,
            16.0,
            confidence=[0.99, 0.99, 0.9, 0.41],
        ),
        **changes,
    )
