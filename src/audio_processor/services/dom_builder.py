"""Build the Docling document (DOM) of a transcript.

Layout: the items are in time order. A level-1 heading opens each 10 minute
block, a group holds each speaker turn, and one text item holds each utterance.

Timing and voice sit in Docling's own ``TrackSource`` field, which survives a
save and reload and is never printed as text. Text items carry no custom
metadata: Docling's chunkers print it, so ids and milliseconds would be
embedded with the speech. The remaining turn facts sit on the turn group.
Chunkers do not print group metadata; a Markdown export does unless it is given
``allowed_meta_names=set()``, and ``export_to_text`` always does.
"""

from __future__ import annotations

import mimetypes
from pathlib import PurePath
from typing import TYPE_CHECKING, Final

from docling_core.types.doc import (
    BaseMeta,  # pyright: ignore[reportPrivateImportUsage]
    DocItemLabel,  # pyright: ignore[reportPrivateImportUsage]
    DoclingDocument,  # pyright: ignore[reportPrivateImportUsage]
    DocumentOrigin,  # pyright: ignore[reportPrivateImportUsage]
    GroupLabel,  # pyright: ignore[reportPrivateImportUsage]
    TrackSource,  # pyright: ignore[reportPrivateImportUsage]
)
from pydantic import ValidationError as PydanticValidationError

from audio_processor.core.models import UtteranceKind
from audio_processor.services.turns import (
    playback_fragment,
    seconds_to_ms,
    time_blocks,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from audio_processor.core.models import ArtifactContext
    from audio_processor.services.turns import SpeakerLabels, Turn

SUMMARY_HEADING: Final = "Summary (machine generated)"
_FALLBACK_NAME: Final = "transcript"
_FALLBACK_MIME: Final = "application/octet-stream"
_HASH_MASK: Final = 2**64 - 1
# TrackSource refuses a cue that does not end after it starts.
_MIN_CUE_SECONDS: Final = 0.001


def _origin(context: ArtifactContext) -> DocumentOrigin | None:
    """Describe the uploaded file, when its hash is known.

    Docling accepts a fixed list of MIME types. ``audio/webm`` and
    ``video/x-matroska`` are not on it, so those are recorded as a generic
    binary.

    Args:
        context (ArtifactContext): Job facts.

    Returns:
        DocumentOrigin | None: None without a hash of the source file.
    """
    if context.source_sha256 is None:
        return None
    name = PurePath(context.source_filename).name or _FALLBACK_NAME
    guessed = mimetypes.guess_type(name)[0] or _FALLBACK_MIME
    # Docling keeps 64 bits of a hash. The full digest is in
    # TranscriptMetadata.json.
    digest = int(context.source_sha256, 16) & _HASH_MASK
    try:
        return DocumentOrigin(filename=name, mimetype=guessed, binary_hash=digest)
    except PydanticValidationError:
        return DocumentOrigin(
            filename=name, mimetype=_FALLBACK_MIME, binary_hash=digest
        )


def _add_summary(document: DoclingDocument, summary: str) -> None:
    """Put the vendor summary first, under its own marked heading.

    Args:
        document (DoclingDocument): Document being built.
        summary (str): Summary, one paragraph per line.
    """
    heading = document.add_heading(text=SUMMARY_HEADING, level=1)
    heading.meta = BaseMeta.model_validate({"audio__is_summary": True})
    for paragraph in summary.splitlines():
        document.add_text(label=DocItemLabel.TEXT, text=paragraph, parent=heading)


def _turn_meta(turn: Turn, label: str | None) -> BaseMeta:
    """Facts about a turn that must not enter the text.

    Args:
        turn (Turn): The turn.
        label (str | None): Speaker label, if one is shown.

    Returns:
        BaseMeta: Group metadata. Unknown values are left out, not guessed.
    """
    fields: dict[str, object] = {
        "audio__start_ms": seconds_to_ms(turn.start),
        "audio__end_ms": seconds_to_ms(turn.end),
        "audio__playback_url": playback_fragment(turn.start, turn.end),
        "audio__utterance_ids": [u.id for u in turn.utterances],
    }
    if turn.speaker is not None:
        fields["audio__speaker_id"] = turn.speaker
        fields["audio__speaker_label"] = label
    if turn.confidence is not None:
        fields["audio__confidence"] = round(turn.confidence, 4)
    return BaseMeta.model_validate(fields)


def _add_turn(
    document: DoclingDocument,
    turn: Turn,
    number: int,
    parent: object,
    labels: SpeakerLabels,
) -> None:
    """Add one turn as a group of text items.

    The first item of a turn starts with the speaker's label, so that a chunk
    holding several turns still reads as dialogue. ``orig`` keeps the words
    alone.

    Args:
        document (DoclingDocument): Document being built.
        turn (Turn): The turn.
        number (int): One-based position of the turn in the recording.
        parent (object): Heading of the turn's time block.
        labels (SpeakerLabels): Display labels.
    """
    label = labels.for_speaker(turn.speaker)
    group = document.add_group(
        label=GroupLabel.SECTION,
        name=f"turn-{number:05d}",
        parent=parent,  # pyright: ignore[reportArgumentType]
    )
    group.meta = _turn_meta(turn, label)
    for position, utterance in enumerate(turn.utterances):
        prefix = f"{label}: " if label and position == 0 else ""
        start = round(utterance.start, 3)
        document.add_text(
            label=DocItemLabel.TEXT,
            text=f"{prefix}{utterance.text}",
            orig=utterance.text,
            parent=group,
            source=TrackSource(
                start_time=start,
                end_time=max(round(utterance.end, 3), start + _MIN_CUE_SECONDS),
                identifier=utterance.id,
                voice=None if turn.speaker is None else label,
            ),
        )


def build_document(
    turns: Sequence[Turn],
    labels: SpeakerLabels,
    context: ArtifactContext,
    summary: str | None = None,
) -> DoclingDocument:
    """Build the Docling document of a transcript.

    Non-speech sounds are left out, so that "[laughs]" is not embedded with the
    speech. They are kept in TranscriptMetadata.json and the other outputs.

    Args:
        turns (Sequence[Turn]): Turns in time order.
        labels (SpeakerLabels): Display labels.
        context (ArtifactContext): Job facts.
        summary (str | None): Vendor summary, if there is one.

    Returns:
        DoclingDocument: The document.
    """
    name = PurePath(context.source_filename).stem or _FALLBACK_NAME
    document = DoclingDocument(name=name, origin=_origin(context))
    if summary:
        _add_summary(document, summary)
    speech = [turn for turn in turns if turn.kind is UtteranceKind.SPEECH]
    number = 0
    for block in time_blocks(speech):
        heading = document.add_heading(text=block.title, level=1)
        for turn in block.turns:
            number += 1
            _add_turn(document, turn, number, heading, labels)
    return document
