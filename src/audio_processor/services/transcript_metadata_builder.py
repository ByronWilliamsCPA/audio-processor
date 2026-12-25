"""Assemble TranscriptMetadata.json from a transcript and its job facts."""

from __future__ import annotations

import math
from importlib.metadata import version as package_version
from pathlib import PurePath
from typing import TYPE_CHECKING, Final, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from audio_processor import __version__
from audio_processor.contracts.transcript_metadata import (
    AsrMetadata,
    AudioProperties,
    AudioQuality,
    DeepgramMetadata,
    Producer,
    SourceInfo,
    Transcription,
    TranscriptMetadata,
    TranscriptSpeaker,
    TranscriptUtterance,
    WordTiming,
)
from audio_processor.core.config import settings
from audio_processor.core.exceptions import ValidationError
from audio_processor.core.models import UtteranceKind
from audio_processor.services.turns import (
    display_text,
    playback_fragment,
    seconds_to_ms,
    speaker_labels,
    speech_words,
)

if TYPE_CHECKING:
    from docling_core.types.doc import (
        DoclingDocument,  # pyright: ignore[reportPrivateImportUsage]
    )

    from audio_processor.core.models import (
        ArtifactContext,
        TranscriptionResult,
        Utterance,
    )
    from audio_processor.services.turns import SpeakerLabels

# How each vendor's word confidence becomes the number we report.
_CONFIDENCE_METHODS: Final[
    dict[str, Literal["vendor_word_mean", "exp_logprob_word_mean"]]
] = {
    "deepgram": "vendor_word_mean",
    "elevenlabs": "exp_logprob_word_mean",
}


def _identifier(supplied: str | None, job_id: str, field: str) -> UUID:
    """Turn a caller's identifier into the UUID the contract asks for.

    Without one, the job identifier stands in: it is what links this file to
    the run that made it.

    Args:
        supplied (str | None): The caller's identifier.
        job_id (str): Processing job.
        field (str): Name used in the error.

    Returns:
        UUID: The identifier.

    Raises:
        ValidationError: If the caller supplied something that is not a UUID.
            Replacing it would silently break the link to the source document.
    """
    if supplied is not None:
        try:
            return UUID(supplied)
        except ValueError:
            msg = f"{field} is not a UUID"
            raise ValidationError(msg, field=field, value=supplied) from None
    try:
        return UUID(job_id)
    except ValueError:
        return uuid5(NAMESPACE_URL, f"audio-processor:job:{job_id}")


def _covered_seconds(spans: list[tuple[float, float]]) -> float:
    """Length of the union of time spans.

    Args:
        spans (list[tuple[float, float]]): Spans in any order.

    Returns:
        float: Seconds covered at least once.
    """
    total, reached = 0.0, 0.0
    for start, end in sorted(spans):
        total += max(0.0, end - max(start, reached))
        reached = max(reached, end)
    return total


def _finite(value: float) -> float | None:
    """Drop infinity and NaN, which JSON cannot carry.

    Args:
        value (float): A measurement.

    Returns:
        float | None: The value, or None.
    """
    return value if math.isfinite(value) else None


def _audio_properties(context: ArtifactContext) -> AudioProperties:
    """Describe the audio.

    Args:
        context (ArtifactContext): Job facts.

    Returns:
        AudioProperties: Duration, conditioning format and original container.
    """
    quality = context.quality
    # #ASSUME: data integrity: quality was measured on the prepared audio, so
    # its sample rate and channels describe what the vendor received. The
    # container is read from the upload's name, which a caller can misname.
    # #VERIFY: the pipeline assesses PreparedAudio.path, not the upload.
    suffix = PurePath(context.source_filename).suffix.lstrip(".").lower()
    return AudioProperties(
        duration_seconds=context.audio_duration_seconds,
        sample_rate_hz=(
            quality.sample_rate if quality else settings.audio_target_sample_rate
        ),
        channels=quality.channels if quality else settings.audio_target_channels,
        format=suffix or "unknown",
    )


def _audio_quality(
    result: TranscriptionResult, context: ArtifactContext
) -> AudioQuality:
    """Report measured quality and how much of the audio holds speech.

    Args:
        result (TranscriptionResult): The prepared transcript.
        context (ArtifactContext): Job facts.

    Returns:
        AudioQuality: Null figures when quality was not assessed.
    """
    # There is no voice activity detector, so speech is where the vendor heard
    # words. The method is named in the output.
    spoken = _covered_seconds([(w.start, w.end) for w in speech_words(result)])
    ratio = round(min(1.0, spoken / context.audio_duration_seconds), 4)
    quality = context.quality
    if quality is None:
        return AudioQuality(snr_db=None, speech_ratio=ratio)
    return AudioQuality(
        snr_db=_finite(quality.snr_db),
        clipping_ratio=quality.clipping_ratio,
        silence_ratio=quality.silence_ratio,
        speech_ratio=ratio,
        quality_level=quality.quality_level.value,
        warnings=quality.warnings,
    )


def _utterance(utterance: Utterance) -> TranscriptUtterance:
    """Convert one utterance to the contract's shape.

    Args:
        utterance (Utterance): Prepared utterance.

    Returns:
        TranscriptUtterance: With times in milliseconds.
    """
    return TranscriptUtterance(
        id=utterance.id,
        start_ms=seconds_to_ms(utterance.start),
        end_ms=seconds_to_ms(utterance.end),
        text=display_text(utterance),
        speaker_id=utterance.speaker,
        confidence=utterance.confidence,
        words=tuple(
            WordTiming(
                text=word.punctuated_word or word.word,
                start_ms=seconds_to_ms(word.start),
                end_ms=seconds_to_ms(word.end),
                confidence=word.confidence,
            )
            for word in utterance.words
        ),
        kind=utterance.kind.value,
        playback_url=playback_fragment(utterance.start, utterance.end),
    )


def _speakers(
    result: TranscriptionResult, labels: SpeakerLabels
) -> tuple[TranscriptSpeaker, ...]:
    """List the speakers with totals that match the utterances in the file.

    Args:
        result (TranscriptionResult): The prepared transcript.
        labels (SpeakerLabels): Display labels.

    Returns:
        tuple[TranscriptSpeaker, ...]: The vendor's speakers first, then any
        that only an utterance names.
    """
    named = dict.fromkeys(
        [s.id for s in result.speakers]
        + [u.speaker for u in result.utterances if u.speaker is not None]
    )
    speakers: list[TranscriptSpeaker] = []
    for identifier in named:
        spoken = [
            u
            for u in result.utterances
            if u.speaker == identifier and u.kind is UtteranceKind.SPEECH
        ]
        speakers.append(
            TranscriptSpeaker(
                id=identifier,
                label=labels.for_speaker(identifier) or identifier,
                speaking_time_seconds=round(sum(u.duration for u in spoken), 3),
                utterance_count=len(spoken),
            )
        )
    return tuple(speakers)


def build_transcript_metadata(
    result: TranscriptionResult,
    context: ArtifactContext,
    document: DoclingDocument,
) -> TranscriptMetadata:
    """Assemble the stage output.

    Args:
        result (TranscriptionResult): The transcript, already prepared.
        context (ArtifactContext): Job facts.
        document (DoclingDocument): The assembled DOM.

    Returns:
        TranscriptMetadata: The file's content.

    Raises:
        ValidationError: If a supplied document or trace identifier is not a
            UUID.
    """
    labels = speaker_labels(result)
    engine = result.metadata
    confidence = engine.confidence_mean
    asr = AsrMetadata(
        provider=engine.provider,
        model=engine.model,
        language=engine.language,
        confidence=confidence,
        confidence_method=(
            None if confidence is None else _CONFIDENCE_METHODS.get(engine.provider)
        ),
        processing_time_seconds=engine.processing_time_seconds,
        diarized=labels.diarized,
        key_terms_count=len(context.keyterms),
        cost_usd=engine.cost_usd,
    )
    return TranscriptMetadata(
        job_id=context.job_id,
        document_id=_identifier(context.document_id, context.job_id, "document_id"),
        trace_id=_identifier(context.trace_id, context.job_id, "trace_id"),
        source_file=context.source_filename,
        source=SourceInfo(
            original_filename=context.source_filename,
            sha256=context.source_sha256,
            audio_sha256=context.audio_sha256,
        ),
        audio_properties=_audio_properties(context),
        audio_quality=_audio_quality(result, context),
        asr_metadata=asr,
        deepgram_metadata=DeepgramMetadata(
            model=asr.model,
            language=asr.language,
            confidence=asr.confidence,
            processing_time_seconds=asr.processing_time_seconds,
        ),
        transcription=Transcription(
            full_text=result.transcript
            or " ".join(display_text(u) for u in result.utterances),
            utterances=tuple(_utterance(u) for u in result.utterances),
        ),
        speakers=_speakers(result, labels),
        summary=result.summary,
        producer=Producer(
            version=__version__,
            docling_core_version=package_version("docling-core"),
            docling_schema_version=document.version,
        ),
        created_at=context.created_at,
        docling_document=document.export_to_dict(),
    )
