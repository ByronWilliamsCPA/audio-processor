"""Render every transcript artifact from one transcription.

``render_artifacts`` is the entry point. It cleans the transcript once, merges
utterances into turns once, and renders each file from that one view, so the
files cannot disagree with each other. Given the same inputs it returns the same
bytes.
"""

from __future__ import annotations

import html
import json
import math
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from audio_processor.core.exceptions import (
    AudioProcessorError,
    ErrorCode,
    ValidationError,
)
from audio_processor.core.models import UtteranceKind
from audio_processor.services.dom_builder import build_document
from audio_processor.services.html_transcript import render_html
from audio_processor.services.review import build_review
from audio_processor.services.transcript_metadata_builder import (
    build_transcript_metadata,
)
from audio_processor.services.turns import (
    clean_text,
    format_clock,
    merge_turns,
    prepared_result,
    seconds_to_ms,
    speaker_labels,
    utterance_pieces,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from audio_processor.core.models import ArtifactContext, TranscriptionResult
    from audio_processor.services.turns import Piece, SpeakerLabels, Turn

DRAFT_NOTICE: Final = (
    "Machine-generated draft transcript. Not reviewed by a person. "
    "Words, names and speaker labels may be wrong."
)
# The same notice cut to fit one subtitle cue.
_NOTICE_CUE: Final = (
    "Machine-generated draft, not reviewed.",
    "Words and speaker names may be wrong.",
)
_NOTICE_SECONDS: Final = 3.0
_NOTICE_MIN_SECONDS: Final = 1.0

CUE_MAX_CHARS: Final = 42
CUE_MAX_LINES: Final = 2
CUE_MAX_SECONDS: Final = 7.0
CUE_MIN_SECONDS: Final = 0.8
# A silence this long inside a turn starts a new cue.
_CUE_BREAK_SILENCE: Final = 2.0
_SENTENCE_ENDS: Final = (".", "?", "!")
# Any run of hyphens before ">", because replacing only "-->" in "--->" would
# leave another "-->" behind.
_TIMING_ARROW: Final = re.compile(r"-{2,}>")
# A cue at least this long closes at the end of a sentence.
_SENTENCE_BREAK_CHARS: Final = CUE_MAX_CHARS // 2

_TEXT: Final = "text/plain; charset=utf-8"
_JSON: Final = "application/json"
ARTIFACT_CONTENT_TYPES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "transcript.txt": _TEXT,
        "transcript_simple.txt": _TEXT,
        "transcript.srt": "application/x-subrip; charset=utf-8",
        "transcript.vtt": "text/vtt; charset=utf-8",
        "transcript.html": "text/html; charset=utf-8",
        "docling_dom.json": _JSON,
        "review.json": _JSON,
        "TranscriptMetadata.json": _JSON,
    }
)


# =============================================================================
# Plain text
# =============================================================================


def _plain_text(
    turns: Sequence[Turn], labels: SpeakerLabels, *, timestamps: bool
) -> str:
    """Render one line per turn.

    Args:
        turns (Sequence[Turn]): Turns in time order.
        labels (SpeakerLabels): Display labels.
        timestamps (bool): Whether to start each line with its time.

    Returns:
        str: The notice, a blank line and the turns.
    """
    lines = [DRAFT_NOTICE, ""]
    for turn in turns:
        label = (
            labels.for_speaker(turn.speaker)
            if turn.kind is UtteranceKind.SPEECH
            else None
        )
        time = f"[{format_clock(turn.start)}] " if timestamps else ""
        speaker = f"{label}: " if label else ""
        lines.append(f"{time}{speaker}{turn.text}")
    return "\n".join(lines) + "\n"


# =============================================================================
# Subtitle cues
# =============================================================================


@dataclass(frozen=True, slots=True)
class Cue:
    """One subtitle.

    Attributes:
        start (float): Start in seconds.
        end (float): End in seconds.
        lines (tuple[str, ...]): At most two lines of text.
        speaker (str | None): Speaker label, when a speaker is known.
    """

    start: float
    end: float
    lines: tuple[str, ...]
    speaker: str | None


def _wrap(words: Sequence[str]) -> tuple[str, ...]:
    """Break words into lines of at most ``CUE_MAX_CHARS`` characters.

    Args:
        words (Sequence[str]): Words no longer than a line.

    Returns:
        tuple[str, ...]: The lines.
    """
    lines: list[str] = []
    for word in words:
        if lines and len(lines[-1]) + 1 + len(word) <= CUE_MAX_CHARS:
            lines[-1] = f"{lines[-1]} {word}"
        else:
            lines.append(word)
    return tuple(lines)


def _split_long(piece: Piece) -> list[tuple[str, float, float]]:
    """Cut a token that is longer than a line, such as a web address.

    Args:
        piece (Piece): A word and its times.

    Returns:
        list[tuple[str, float, float]]: Parts that each fit a line.
    """
    return [
        (piece.text[i : i + CUE_MAX_CHARS], piece.start, piece.end)
        for i in range(0, len(piece.text), CUE_MAX_CHARS)
    ]


def _breaks_before(
    words: list[tuple[str, float, float]],
    following: tuple[str, float, float],
    prefix: tuple[str, ...],
) -> bool:
    """Tell whether the next word needs a new cue.

    Args:
        words (list[tuple[str, float, float]]): Words of the current cue.
        following (tuple[str, float, float]): The next word.
        prefix (tuple[str, ...]): Speaker label shown in the current cue.

    Returns:
        bool: True when the cue would be too long, too slow, would span a
        silence, or a sentence has just ended and the cue is not tiny.
    """
    texts = [*prefix, *(text for text, _, _ in words)]
    sentence_over = (
        words[-1][0].endswith(_SENTENCE_ENDS)
        and len(" ".join(texts)) >= _SENTENCE_BREAK_CHARS
    )
    return (
        sentence_over
        or len(_wrap([*texts, following[0]])) > CUE_MAX_LINES
        or following[2] - words[0][1] > CUE_MAX_SECONDS
        or following[1] - words[-1][2] > _CUE_BREAK_SILENCE
    )


def _turn_cues(turn: Turn, speaker: str | None, *, show_speaker: bool) -> list[Cue]:
    """Cut one turn into cues.

    Args:
        turn (Turn): The turn.
        speaker (str | None): Its speaker label.
        show_speaker (bool): Whether the first cue names the speaker.

    Returns:
        list[Cue]: Cues in time order.
    """
    words = [
        part
        for utterance in turn.utterances
        for piece in utterance_pieces(utterance)
        for part in _split_long(piece)
    ]
    prefix: tuple[str, ...] = ()
    if show_speaker and speaker:
        prefix = (f"{speaker}:"[:CUE_MAX_CHARS],)
    cues: list[Cue] = []
    current: list[tuple[str, float, float]] = []

    def close() -> None:
        start = current[0][1]
        end = min(max(end for _, _, end in current), start + CUE_MAX_SECONDS)
        lines = _wrap([*prefix, *(text for text, _, _ in current)])
        # A long label beside a long word can need a third line; drop the label.
        if len(lines) > CUE_MAX_LINES:
            lines = _wrap([text for text, _, _ in current])
        cues.append(Cue(start, max(end, start), lines, speaker))

    for word in words:
        if current and _breaks_before(current, word, prefix):
            close()
            current, prefix = [], ()
        current.append(word)
    if current:
        close()
    return cues


def _timed(cues: list[Cue], duration: float) -> list[Cue]:
    """Order cues and give very short ones time to be read.

    A short cue is lengthened only into silence, never over the next cue.
    Overlap that is really in the audio is kept.

    Args:
        cues (list[Cue]): Cues in any order.
        duration (float): Duration of the recording.

    Returns:
        list[Cue]: Cues in time order, each ending after it starts.
    """
    ordered = sorted(cues, key=lambda c: (c.start, c.end))
    timed: list[Cue] = []
    for index, cue in enumerate(ordered):
        following = ordered[index + 1].start if index + 1 < len(ordered) else duration
        end = max(cue.end, min(cue.start + CUE_MIN_SECONDS, following))
        end = max(end, cue.start + 0.001)
        timed.append(Cue(cue.start, end, cue.lines, cue.speaker))
    return timed


def build_cues(
    turns: Sequence[Turn], labels: SpeakerLabels, duration: float
) -> list[Cue]:
    """Cut the turns into subtitle cues.

    A speaker is named in the text when the speaker changes. Sounds are their
    own cues and do not count as a change.

    Args:
        turns (Sequence[Turn]): Turns in time order.
        labels (SpeakerLabels): Display labels.
        duration (float): Duration of the recording.

    Returns:
        list[Cue]: Cues in time order.
    """
    cues: list[Cue] = []
    previous: str | None = None
    for turn in turns:
        if turn.kind is UtteranceKind.AUDIO_EVENT:
            cues += _turn_cues(turn, None, show_speaker=False)
            continue
        speaker = labels.for_speaker(turn.speaker)
        cues += _turn_cues(turn, speaker, show_speaker=speaker != previous)
        previous = speaker
    return _timed(cues, duration)


def _clock_ms(seconds: float, separator: str) -> str:
    """Format a cue time.

    Args:
        seconds (float): Offset into the recording.
        separator (str): Between seconds and milliseconds.

    Returns:
        str: For example ``00:01:02,345``.
    """
    total = seconds_to_ms(seconds)
    return f"{format_clock(total // 1000)}{separator}{total % 1000:03d}"


def _notice_cue(cues: Sequence[Cue]) -> Cue:
    """Make the opening cue that says the captions are a draft.

    It overlaps the first words by at most one second when speech starts at
    once, so that it is always visible.

    Args:
        cues (Sequence[Cue]): The transcript's cues.

    Returns:
        Cue: The notice.
    """
    first = cues[0].start if cues else _NOTICE_SECONDS
    end = min(_NOTICE_SECONDS, max(first, _NOTICE_MIN_SECONDS))
    return Cue(0.0, end, _NOTICE_CUE, None)


def _cue_lines(cue: Cue) -> list[str]:
    """Keep cue text from being read as a timing line.

    Args:
        cue (Cue): The cue.

    Returns:
        list[str]: Its lines.
    """
    return [_TIMING_ARROW.sub("->", line) for line in cue.lines]


def _srt(cues: Sequence[Cue]) -> str:
    """Render SubRip subtitles.

    Args:
        cues (Sequence[Cue]): The transcript's cues.

    Returns:
        str: The file, starting with the draft notice.
    """
    blocks = [
        "\n".join(
            [
                str(number),
                f"{_clock_ms(cue.start, ',')} --> {_clock_ms(cue.end, ',')}",
                *_cue_lines(cue),
            ]
        )
        for number, cue in enumerate([_notice_cue(cues), *cues], 1)
    ]
    return "\n\n".join(blocks) + "\n"


def _vtt(cues: Sequence[Cue], provenance: str) -> str:
    """Render WebVTT subtitles.

    Args:
        cues (Sequence[Cue]): The transcript's cues.
        provenance (str): One line naming the engine and date.

    Returns:
        str: The file, with the draft notice as a note and as the first cue.
    """
    note = _TIMING_ARROW.sub("->", clean_text(provenance))
    blocks = ["WEBVTT", f"NOTE\n{DRAFT_NOTICE}\n{note}"]
    for number, cue in enumerate([_notice_cue(cues), *cues], 1):
        # #CRITICAL: security: a player parses cue text as markup, so vendor
        # words are escaped. Arrows are shortened first, because docling's WebVTT
        # parser rejects "-->" even when it is escaped.
        # #VERIFY: tests parse the file with docling and compare the cue text.
        text = "\n".join(html.escape(line, quote=False) for line in _cue_lines(cue))
        if cue.speaker:
            text = f"<v {html.escape(cue.speaker, quote=False)}>{text}</v>"
        timing = f"{_clock_ms(cue.start, '.')} --> {_clock_ms(cue.end, '.')}"
        blocks.append(f"{number}\n{timing}\n{text}")
    return "\n\n".join(blocks) + "\n"


# =============================================================================
# All artifacts
# =============================================================================


def _require_speech(result: TranscriptionResult) -> None:
    """Refuse to render a transcript that holds no speech.

    Args:
        result (TranscriptionResult): The prepared transcript.

    Raises:
        AudioProcessorError: ``TRANSCRIPT_PARSE_ERROR`` when there is text but
            no utterance to carry it, otherwise ``NO_SPEECH``.
    """
    if any(u.kind is UtteranceKind.SPEECH for u in result.utterances):
        return
    if result.transcript and not result.utterances:
        msg = "the transcript has text but no timed utterances"
        raise AudioProcessorError(msg, error_code=ErrorCode.TRANSCRIPT_PARSE_ERROR)
    msg = "no speech was recognised in the audio"
    raise AudioProcessorError(msg, error_code=ErrorCode.NO_SPEECH)


def _require_duration(context: ArtifactContext) -> None:
    """Refuse a duration that no share or cue time can be computed from.

    Args:
        context (ArtifactContext): Job facts.

    Raises:
        ValidationError: If the duration is not a positive, finite number.
    """
    duration = context.audio_duration_seconds
    if not (math.isfinite(duration) and duration > 0):
        msg = "audio duration must be a positive number of seconds"
        raise ValidationError(msg, field="audio_duration_seconds", value=duration)


def render_artifacts(
    result: TranscriptionResult, context: ArtifactContext
) -> dict[str, str]:
    """Render every artifact of a finished transcription.

    Any failure is raised, so a job never completes with some artifacts missing.
    ``AudioProcessorError`` carries ``NO_SPEECH`` or ``TRANSCRIPT_PARSE_ERROR``.
    ``ValidationError`` means the audio duration is not positive, or a supplied
    document or trace identifier is not a UUID.

    Args:
        result (TranscriptionResult): The vendor's transcript.
        context (ArtifactContext): Job facts, review budget and, for a
            cross-check, the second transcript.

    Returns:
        dict[str, str]: File name to file content, one entry for every name in
        ``ARTIFACT_CONTENT_TYPES``.
    """
    _require_duration(context)
    prepared = prepared_result(result, context.audio_duration_seconds)
    _require_speech(prepared)
    labels = speaker_labels(prepared)
    turns = merge_turns(prepared.utterances)
    review = build_review(prepared, context)
    document = build_document(turns, labels, context, prepared.summary)
    metadata = build_transcript_metadata(prepared, context, document)
    cues = build_cues(turns, labels, context.audio_duration_seconds)
    engine = prepared.metadata
    provenance = (
        f"Produced by {engine.provider} ({engine.model}) on "
        f"{context.created_at.date().isoformat()}."
    )
    artifacts = {
        "transcript.txt": _plain_text(turns, labels, timestamps=True),
        "transcript_simple.txt": _plain_text(turns, labels, timestamps=False),
        "transcript.srt": _srt(cues),
        "transcript.vtt": _vtt(cues, provenance),
        "transcript.html": render_html(prepared, context, turns, labels, review),
        "docling_dom.json": json.dumps(
            document.export_to_dict(), indent=2, ensure_ascii=False
        )
        + "\n",
        "review.json": review.model_dump_json(indent=2) + "\n",
        "TranscriptMetadata.json": metadata.model_dump_json(indent=2) + "\n",
    }
    return {name: artifacts[name] for name in ARTIFACT_CONTENT_TYPES}
