"""Turns, time blocks and the other helpers every transcript output shares.

The text files, the HTML page and the Docling DOM group utterances the same way,
so that grouping lives here once. Subtitles reuse it only to join fragments
before cutting them into short cues.

Vendor text is cleaned and vendor times are clamped once, in
``prepared_result``, so that no output has to repeat it.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from audio_processor.core.exceptions import AudioProcessorError, ErrorCode
from audio_processor.core.models import UtteranceKind, speaker_label

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from audio_processor.core.models import TranscriptionResult, Utterance, Word

TURN_MAX_GAP_SECONDS: Final = 3.0
TURN_MAX_SECONDS: Final = 60.0
BLOCK_SECONDS: Final = 600.0
UNKNOWN_SPEAKER: Final = "Unknown speaker"
# Vendor times carry float noise; a gap of exactly the limit must still join.
_EPSILON: Final = 1e-6


# =============================================================================
# Text and time helpers
# =============================================================================


def clean_text(text: str) -> str:
    """Make vendor text safe to put on one line of any output format.

    Control characters and lone surrogates are removed and every run of
    whitespace, including line breaks, becomes one space. A vendor string can
    therefore never start a new line in a text file or subtitle file.

    Args:
        text (str): Text as the vendor sent it.

    Returns:
        str: The text on a single line, without leading or trailing space.
    """
    kept = "".join(
        char
        for char in text
        if char.isspace() or unicodedata.category(char) not in {"Cc", "Cs"}
    )
    return " ".join(kept.split())


def seconds_to_ms(seconds: float) -> int:
    """Convert seconds to whole milliseconds by rounding.

    Truncating instead would turn 1.001 s into 1000 ms.

    Args:
        seconds (float): Time in seconds.

    Returns:
        int: Time in milliseconds.
    """
    return round(seconds * 1000)


def format_clock(seconds: float) -> str:
    """Format a time as HH:MM:SS, dropping the fraction of a second.

    Args:
        seconds (float): Time in seconds.

    Returns:
        str: For example ``01:02:03``.
    """
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def playback_fragment(start: float, end: float) -> str:
    """Build the relative W3C media fragment for a time span.

    The reader resolves it against the source recording.

    Args:
        start (float): Start in seconds.
        end (float): End in seconds.

    Returns:
        str: For example ``#t=1.5,3.2``.
    """

    def trim(value: float) -> str:
        return f"{seconds_to_ms(value) / 1000:.3f}".rstrip("0").rstrip(".")

    return f"#t={trim(start)},{trim(end)}"


def event_label(text: str) -> str:
    """Write a non-speech sound the same way for every vendor.

    Args:
        text (str): Vendor text such as ``(laughs)`` or ``[applause]``.

    Returns:
        str: The description in square brackets.
    """
    inner = clean_text(text).strip("()[] ")
    return f"[{inner or 'sound'}]"


def display_text(utterance: Utterance) -> str:
    """Text of an utterance as a reader should see it.

    Args:
        utterance (Utterance): Speech or a non-speech sound.

    Returns:
        str: The words, or the bracketed description of a sound.
    """
    if utterance.kind is UtteranceKind.AUDIO_EVENT:
        return event_label(utterance.text)
    return utterance.text


# =============================================================================
# Preparation
# =============================================================================


def _span(start: float, end: float, duration: float) -> tuple[float, float]:
    """Keep a time span inside the audio and never ending before it starts.

    Args:
        start (float): Vendor start in seconds.
        end (float): Vendor end in seconds.
        duration (float): Audio duration; 0 or less means unknown.

    Returns:
        tuple[float, float]: The corrected start and end.

    Raises:
        AudioProcessorError: If a time is not a finite number.
    """
    if not (math.isfinite(start) and math.isfinite(end)):
        msg = "The transcript holds a time that is not a number"
        raise AudioProcessorError(msg, error_code=ErrorCode.TRANSCRIPT_PARSE_ERROR)
    # #ASSUME: data integrity: the duration is that of the exact file the vendor
    # received, so no real word can end after it. Deepgram's last utterance has
    # been seen to overshoot by about 2 s.
    # #VERIFY: the pipeline passes PreparedAudio.duration_seconds, not a value
    # estimated from a compressed source file.
    limit = duration if duration > 0 else math.inf
    start = min(max(start, 0.0), limit)
    return start, min(max(end, start), limit)


def _prepared_word(word: Word, duration: float) -> Word:
    """Clean one word and clamp its times.

    Args:
        word (Word): Word as parsed.
        duration (float): Audio duration in seconds.

    Returns:
        Word: The corrected word.
    """
    start, end = _span(word.start, word.end, duration)
    punctuated = word.punctuated_word
    return word.model_copy(
        update={
            "word": clean_text(word.word),
            "punctuated_word": None if punctuated is None else clean_text(punctuated),
            "start": start,
            "end": end,
        }
    )


def _prepared_utterances(
    utterances: Iterable[Utterance], duration: float
) -> tuple[Utterance, ...]:
    """Clean utterances, drop blank ones and put them in time order.

    Args:
        utterances (Iterable[Utterance]): Utterances as parsed.
        duration (float): Audio duration in seconds.

    Returns:
        tuple[Utterance, ...]: Utterances in (start, end, id) order.
    """
    prepared: list[Utterance] = []
    for utterance in utterances:
        text = clean_text(utterance.text)
        if not text:
            continue
        start, end = _span(utterance.start, utterance.end, duration)
        words = (_prepared_word(word, duration) for word in utterance.words)
        prepared.append(
            utterance.model_copy(
                update={
                    "text": text,
                    "start": start,
                    "end": end,
                    "words": tuple(
                        w for w in words if (w.punctuated_word or w.word).strip()
                    ),
                }
            )
        )
    prepared.sort(key=lambda u: (u.start, u.end, u.id))
    return tuple(prepared)


def prepared_result(
    result: TranscriptionResult, duration_seconds: float
) -> TranscriptionResult:
    """Clean every vendor string and time once, before any output is written.

    Args:
        result (TranscriptionResult): Parsed transcript.
        duration_seconds (float): Duration of the audio that was transcribed.

    Returns:
        TranscriptionResult: A corrected copy with utterances in time order.
    """
    summary = result.summary
    if summary is not None:
        paragraphs = (clean_text(line) for line in summary.splitlines())
        summary = "\n".join(p for p in paragraphs if p) or None
    return result.model_copy(
        update={
            "transcript": clean_text(result.transcript),
            "summary": summary,
            "utterances": _prepared_utterances(result.utterances, duration_seconds),
            "speakers": tuple(
                s.model_copy(update={"label": clean_text(s.label)})
                for s in result.speakers
            ),
        }
    )


# =============================================================================
# Speakers
# =============================================================================


@dataclass(frozen=True, slots=True)
class SpeakerLabels:
    """Display labels for the speakers of one transcript.

    Attributes:
        labels (Mapping[str, str]): Label of each speaker identifier.
        diarized (bool): Whether the transcript names any speaker at all.
    """

    labels: Mapping[str, str]
    diarized: bool

    def for_speaker(self, speaker: str | None) -> str | None:
        """Label to print beside an utterance.

        An unknown speaker is named as unknown only when other speech has a
        speaker. Without that, a reader would take the line to continue the
        previous speaker. When speaker labels are off, nothing is printed.

        Args:
            speaker (str | None): Speaker identifier, or None when unknown.

        Returns:
            str | None: The label, or None when nothing should be printed.
        """
        if speaker is None:
            return UNKNOWN_SPEAKER if self.diarized else None
        return self.labels.get(speaker) or speaker_label(speaker)


def speaker_labels(result: TranscriptionResult) -> SpeakerLabels:
    """Collect the display labels of a transcript.

    Args:
        result (TranscriptionResult): Parsed transcript.

    Returns:
        SpeakerLabels: Label lookup for every output.
    """
    return SpeakerLabels(
        labels={s.id: s.label for s in result.speakers if s.label},
        diarized=any(u.speaker is not None for u in result.utterances),
    )


# =============================================================================
# Turns and time blocks
# =============================================================================


@dataclass(frozen=True, slots=True)
class Turn:
    """A run of speech by one speaker, or a single non-speech sound.

    Attributes:
        start (float): Start of the first utterance in seconds.
        end (float): Latest end of any utterance in seconds.
        speaker (str | None): Speaker identifier, or None when unknown.
        kind (UtteranceKind): Speech or audio event.
        utterances (tuple[Utterance, ...]): The utterances joined, in order.
    """

    start: float
    end: float
    speaker: str | None
    kind: UtteranceKind
    utterances: tuple[Utterance, ...]

    @property
    def text(self) -> str:
        """Text of the turn as a reader should see it.

        Returns:
            str: The utterance texts joined by spaces.
        """
        return " ".join(display_text(u) for u in self.utterances)

    @property
    def confidence(self) -> float | None:
        """Mean utterance confidence, weighted by duration.

        Returns:
            float | None: None when no utterance reports a confidence.
        """
        scored = [
            (u.confidence, max(u.duration, _EPSILON))
            for u in self.utterances
            if u.confidence is not None
        ]
        if not scored:
            return None
        total = sum(weight for _, weight in scored)
        return min(1.0, sum(c * weight for c, weight in scored) / total)


def merge_turns(
    utterances: Iterable[Utterance],
    max_gap: float = TURN_MAX_GAP_SECONDS,
    max_turn_seconds: float = TURN_MAX_SECONDS,
) -> tuple[Turn, ...]:
    """Join neighbouring speech of one speaker into turns.

    An utterance joins the turn before it only when both are speech, both name
    the same known speaker, the silence between them is at most ``max_gap`` and
    the joined turn is at most ``max_turn_seconds`` long. An unknown speaker is
    never joined, because that would claim two utterances share a voice.

    Args:
        utterances (Iterable[Utterance]): Utterances in any order.
        max_gap (float): Longest silence inside a turn, in seconds.
        max_turn_seconds (float): Longest turn made by joining, in seconds.

    Returns:
        tuple[Turn, ...]: Turns in start order. No utterance is lost.
    """
    turns: list[Turn] = []
    for utterance in sorted(utterances, key=lambda u: (u.start, u.end, u.id)):
        previous = turns[-1] if turns else None
        if (
            previous is not None
            and utterance.kind is UtteranceKind.SPEECH
            and previous.kind is UtteranceKind.SPEECH
            and utterance.speaker is not None
            and utterance.speaker == previous.speaker
            and utterance.start - previous.end <= max_gap + _EPSILON
            and max(previous.end, utterance.end) - previous.start
            <= max_turn_seconds + _EPSILON
        ):
            turns[-1] = Turn(
                previous.start,
                max(previous.end, utterance.end),
                previous.speaker,
                previous.kind,
                (*previous.utterances, utterance),
            )
        else:
            turns.append(
                Turn(
                    utterance.start,
                    utterance.end,
                    utterance.speaker,
                    utterance.kind,
                    (utterance,),
                )
            )
    return tuple(turns)


@dataclass(frozen=True, slots=True)
class TimeBlock:
    """The turns that start inside one fixed stretch of the recording.

    Attributes:
        start (float): Start of the stretch in seconds.
        title (str): Heading text such as ``00:10:00 to 00:20:00``.
        turns (tuple[Turn, ...]): Turns in start order.
    """

    start: float
    title: str
    turns: tuple[Turn, ...]


def time_blocks(
    turns: Sequence[Turn], block_seconds: float = BLOCK_SECONDS
) -> tuple[TimeBlock, ...]:
    """Group turns under fixed time blocks, leaving out empty blocks.

    Args:
        turns (Sequence[Turn]): Turns in start order.
        block_seconds (float): Length of one block in seconds.

    Returns:
        tuple[TimeBlock, ...]: Blocks in time order.
    """
    grouped: dict[int, list[Turn]] = {}
    for turn in turns:
        grouped.setdefault(int(turn.start // block_seconds), []).append(turn)
    return tuple(
        TimeBlock(
            start=index * block_seconds,
            title=(
                f"{format_clock(index * block_seconds)} to "
                f"{format_clock((index + 1) * block_seconds)}"
            ),
            turns=tuple(members),
        )
        for index, members in sorted(grouped.items())
    )


# =============================================================================
# Timed words
# =============================================================================


@dataclass(frozen=True, slots=True)
class Piece:
    """One displayed token of an utterance and when it was said.

    Attributes:
        text (str): Token as written in the utterance text.
        start (float): Start in seconds.
        end (float): End in seconds.
        word_index (int | None): Position in ``utterance.words``, or None when
            the time was estimated.
        joined (bool): Written without a space after the token before it, as
            Japanese, Chinese and Thai words are.
    """

    text: str
    start: float
    end: float
    word_index: int | None = None
    joined: bool = False


def _located_pieces(text: str, words: Sequence[Word]) -> tuple[Piece, ...] | None:
    """Find where each word sits in the text, with or without spaces.

    Args:
        text (str): Text of the utterance.
        words (Sequence[Word]): Its words in order.

    Returns:
        tuple[Piece, ...] | None: One piece per word, or None when the words do
        not spell exactly the text.
    """
    pieces: list[Piece] = []
    used = 0
    for index, word in enumerate(words):
        for part in (word.punctuated_word or word.word).split():
            found = text.find(part, used)
            if found < 0 or text[used:found].strip():
                return None
            pieces.append(
                Piece(
                    part,
                    word.start,
                    max(word.start, word.end),
                    index,
                    joined=bool(pieces) and found == used,
                )
            )
            used = found + len(part)
    if text[used:].strip():
        return None
    return tuple(pieces) or None


def utterance_pieces(utterance: Utterance) -> tuple[Piece, ...]:
    """Split an utterance into tokens with times.

    Vendor word times are used when the words spell the text, or account for
    its space-separated tokens one to one. Otherwise times are spread over the
    utterance by character count, so that the text is never changed to fit the
    words.

    Args:
        utterance (Utterance): Speech or a non-speech sound.

    Returns:
        tuple[Piece, ...]: Tokens in text order.
    """
    text = display_text(utterance)
    if utterance.kind is UtteranceKind.SPEECH:
        located = _located_pieces(text, utterance.words)
        if located is not None:
            return located
    tokens = text.split()
    spoken = [
        (part, index, word)
        for index, word in enumerate(utterance.words)
        for part in (word.punctuated_word or word.word).split()
    ]
    if utterance.kind is UtteranceKind.SPEECH and len(spoken) == len(tokens):
        return tuple(
            Piece(token, word.start, max(word.start, word.end), index)
            for token, (_, index, word) in zip(tokens, spoken, strict=True)
        )
    total = sum(len(token) + 1 for token in tokens)
    pieces: list[Piece] = []
    used = 0
    for token in tokens:
        start = utterance.start + utterance.duration * used / total
        used += len(token) + 1
        pieces.append(
            Piece(token, start, utterance.start + utterance.duration * used / total)
        )
    return tuple(pieces)


@dataclass(frozen=True, slots=True)
class SpokenWord:
    """One spoken word and where it sits in the transcript.

    Attributes:
        text (str): Word as written.
        start (float): Start in seconds.
        end (float): End in seconds.
        confidence (float | None): Vendor confidence, or None when unknown.
        speaker (str | None): Speaker identifier, or None when unknown.
        utterance_id (str): Utterance holding the word.
        word_index (int | None): Position in that utterance's words, or None
            when the whole utterance stands in for them.
    """

    text: str
    start: float
    end: float
    confidence: float | None
    speaker: str | None
    utterance_id: str
    word_index: int | None


def speech_words(result: TranscriptionResult) -> tuple[SpokenWord, ...]:
    """List every spoken word of a transcript in time order.

    An utterance without word timings is returned as one entry carrying its
    whole text. Non-speech sounds are left out.

    Args:
        result (TranscriptionResult): Parsed transcript.

    Returns:
        tuple[SpokenWord, ...]: Words ordered by start time.
    """
    words: list[SpokenWord] = []
    for utterance in result.utterances:
        if utterance.kind is not UtteranceKind.SPEECH:
            continue
        if not utterance.words:
            words.append(
                SpokenWord(
                    utterance.text,
                    utterance.start,
                    utterance.end,
                    utterance.confidence,
                    utterance.speaker,
                    utterance.id,
                    None,
                )
            )
            continue
        words.extend(
            SpokenWord(
                word.punctuated_word or word.word,
                word.start,
                word.end,
                word.confidence,
                utterance.speaker,
                utterance.id,
                index,
            )
            for index, word in enumerate(utterance.words)
        )
    words.sort(key=lambda w: (w.start, w.end))
    return tuple(words)
