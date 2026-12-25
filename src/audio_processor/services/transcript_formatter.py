"""Render every transcript artifact from one transcription.

``render_artifacts`` is the entry point. It cleans the transcript once, merges
utterances into turns once, and renders each file from that one view, so the
files cannot disagree with each other. Given the same inputs it returns the same
bytes.
"""

from __future__ import annotations

import heapq
import html
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NamedTuple

from audio_processor.core.artifact_store import ARTIFACT_CONTENT_TYPES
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
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Sequence

    from audio_processor.core.models import ArtifactContext, TranscriptionResult
    from audio_processor.services.review import ReviewReport
    from audio_processor.services.turns import Piece, SpeakerLabels, Turn

logger = get_logger(__name__)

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


class _Token(NamedTuple):
    """A word, or part of one, to be placed in a cue.

    Attributes:
        text (str): At most one line of characters.
        start (float): Start in seconds.
        end (float): End in seconds.
        joined (bool): Written without a space after the token before it.
    """

    text: str
    start: float
    end: float
    joined: bool


def _join(words: Sequence[_Token]) -> str:
    """Put tokens back together as they are written.

    Args:
        words (Sequence[_Token]): Tokens in order.

    Returns:
        str: The text.
    """
    text = "".join(f"{'' if w.joined else ' '}{w.text}" for w in words)
    return text.lstrip(" ")


def _wrap(words: Sequence[_Token]) -> tuple[str, ...]:
    """Break words into lines of at most ``CUE_MAX_CHARS`` characters.

    Args:
        words (Sequence[_Token]): Words no longer than a line.

    Returns:
        tuple[str, ...]: The lines.
    """
    lines: list[str] = []
    for word in words:
        gap = "" if word.joined else " "
        if lines and len(lines[-1]) + len(gap) + len(word.text) <= CUE_MAX_CHARS:
            lines[-1] = f"{lines[-1]}{gap}{word.text}"
        else:
            lines.append(word.text)
    return tuple(lines)


def _split_long(piece: Piece) -> list[_Token]:
    """Cut a token that is longer than a line, such as a web address.

    Each part gets its share of the token's time, so that the parts are shown
    one after another and not all at once.

    Args:
        piece (Piece): A word and its times.

    Returns:
        list[_Token]: Parts that each fit a line.
    """
    size = len(piece.text)
    span = piece.end - piece.start
    return [
        _Token(
            piece.text[i : i + CUE_MAX_CHARS],
            piece.start + span * i / size,
            # Counted back from the end, so that a whole token keeps its time.
            piece.end - span * max(size - i - CUE_MAX_CHARS, 0) / size,
            piece.joined or i > 0,
        )
        for i in range(0, size, CUE_MAX_CHARS)
    ]


def _breaks_before(
    words: list[_Token],
    following: _Token,
    prefix: tuple[_Token, ...],
) -> bool:
    """Tell whether the next word needs a new cue.

    Args:
        words (list[_Token]): Words of the current cue.
        following (_Token): The next word.
        prefix (tuple[_Token, ...]): Speaker label shown in the current cue.

    Returns:
        bool: True when the cue would be too long, too slow, would span a
        silence, or a sentence has just ended and the cue is not tiny.
    """
    shown = [*prefix, *words]
    sentence_over = (
        words[-1].text.endswith(_SENTENCE_ENDS)
        and len(_join(shown)) >= _SENTENCE_BREAK_CHARS
    )
    return (
        sentence_over
        or len(_wrap([*shown, following])) > CUE_MAX_LINES
        or following.end - words[0].start > CUE_MAX_SECONDS
        or following.start - words[-1].end > _CUE_BREAK_SILENCE
    )


def _turn_tokens(turn: Turn) -> list[_Token]:
    """Split one turn into words that each fit a cue line.

    Args:
        turn (Turn): The turn.

    Returns:
        list[_Token]: Words in reading order.
    """
    return [
        part
        for utterance in turn.utterances
        for piece in utterance_pieces(utterance)
        for part in _split_long(piece)
    ]


def _next_cue(
    words: Sequence[_Token], first: int, speaker: str | None, *, show_speaker: bool
) -> tuple[Cue, int]:
    """Cut the cue that starts at one word of a turn.

    Args:
        words (Sequence[_Token]): Words of the turn.
        first (int): Position of the cue's first word.
        speaker (str | None): The turn's speaker label.
        show_speaker (bool): Whether the cue names the speaker.

    Returns:
        tuple[Cue, int]: The cue and the position of the next one's first word.
    """
    prefix: tuple[_Token, ...] = ()
    if show_speaker and speaker:
        prefix = (_Token(f"{speaker}:"[:CUE_MAX_CHARS], 0.0, 0.0, joined=False),)
    current = [words[first]]
    stop = first + 1
    while stop < len(words) and not _breaks_before(current, words[stop], prefix):
        current.append(words[stop])
        stop += 1
    start = current[0].start
    end = min(max(w.end for w in current), start + CUE_MAX_SECONDS)
    # The first word of a cue follows the label, if any, after a space.
    shown = [current[0]._replace(joined=False), *current[1:]]
    lines = _wrap([*prefix, *shown])
    # A long label beside a long word can need a third line; drop the label.
    if len(lines) > CUE_MAX_LINES:
        lines = _wrap(shown)
    return Cue(start, max(end, start), lines, speaker), stop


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
    # A stable sort: cues that start together keep the order they were cut in,
    # which is the order their speaker names assume.
    ordered = sorted(cues, key=lambda c: c.start)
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

    Cues are cut in the order they are shown, not turn by turn, so that the
    speaker is named whenever the voice on screen changes, also when people
    talk over each other. Sounds are their own cues and do not count as a
    change.

    Args:
        turns (Sequence[Turn]): Turns in time order.
        labels (SpeakerLabels): Display labels.
        duration (float): Duration of the recording.

    Returns:
        list[Cue]: Cues in time order.
    """
    words = [_turn_tokens(turn) for turn in turns]
    # The next uncut word of every turn: (its start, turn, position).
    waiting = [
        (tokens[0].start, turn, 0) for turn, tokens in enumerate(words) if tokens
    ]
    heapq.heapify(waiting)
    cues: list[Cue] = []
    previous: str | None = None
    while waiting:
        _, turn, first = heapq.heappop(waiting)
        sound = turns[turn].kind is UtteranceKind.AUDIO_EVENT
        speaker = None if sound else labels.for_speaker(turns[turn].speaker)
        cue, stop = _next_cue(
            words[turn],
            first,
            speaker,
            show_speaker=not sound and speaker != previous,
        )
        cues.append(cue)
        if not sound:
            previous = speaker
        if stop < len(words[turn]):
            heapq.heappush(waiting, (words[turn][stop].start, turn, stop))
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


def _printable(name: str) -> str:
    """Remove the characters of an upload's name that no file can hold.

    Spaces are kept as they are, because the name identifies the source.

    Args:
        name (str): Name as the client sent it.

    Returns:
        str: The name without control characters and lone surrogates.
    """
    return "".join(c for c in name if unicodedata.category(c) not in {"Cc", "Cs"})


def _with_cross_check(
    prepared: TranscriptionResult, context: ArtifactContext, alone: ReviewReport
) -> ReviewReport:
    """Add the second vendor's findings to the review list.

    Both vendors are paid by now, so a comparison that fails costs the job its
    findings, not its transcript.

    Args:
        prepared (TranscriptionResult): The prepared transcript.
        context (ArtifactContext): Job facts and any second transcript.
        alone (ReviewReport): The list without a second transcript.

    Returns:
        ReviewReport: The content of review.json.
    """
    if context.secondary_result is None and context.cross_check_failure is None:
        return alone
    try:
        return build_review(prepared, context)
    except Exception as exc:  # noqa: BLE001 - the transcript must still be written
        # Only the type: the message of an unexpected error can quote speech.
        logger.warning("cross_check_comparison_failed", error=type(exc).__name__)
        note = "No cross-check: the two transcripts could not be compared."
        return alone.model_copy(update={"notes": (*alone.notes, note)})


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
    # #EDGE: security: the client chooses the upload's name, and a surrogate in
    # it would fail JSON output after the transcription was already paid for.
    # #VERIFY: test_an_upload_name_with_unencodable_characters_still_renders.
    context = context.model_copy(
        update={"source_filename": _printable(context.source_filename)}
    )
    prepared = prepared_result(result, context.audio_duration_seconds)
    _require_speech(prepared)
    labels = speaker_labels(prepared)
    turns = merge_turns(prepared.utterances)
    # ADR-012: a cross-check adds to review.json and nothing else, so the page
    # is rendered from the list as it is without one.
    alone = build_review(
        prepared,
        context.model_copy(
            update={"secondary_result": None, "cross_check_failure": None}
        ),
    )
    review = _with_cross_check(prepared, context, alone)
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
        "transcript.html": render_html(prepared, context, turns, labels, alone),
        "docling_dom.json": json.dumps(
            document.export_to_dict(), indent=2, ensure_ascii=False
        )
        + "\n",
        "review.json": review.model_dump_json(indent=2) + "\n",
        "TranscriptMetadata.json": metadata.model_dump_json(indent=2) + "\n",
    }
    return {name: artifacts[name] for name in ARTIFACT_CONTENT_TYPES}
