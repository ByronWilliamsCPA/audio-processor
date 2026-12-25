"""Turn a vendor's word list into our transcription result.

Both vendors are read the same way: speech segments are built from words,
because the vendors' own segments can break in the middle of a sentence.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

from audio_processor.core.exceptions import ErrorCode, TranscriptionError
from audio_processor.core.models import (
    Speaker,
    TranscriptionMetadata,
    TranscriptionResult,
    Utterance,
    UtteranceKind,
    Word,
    speaker_label,
    utterance_id,
)
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

logger = get_logger(__name__)

# A silence longer than this starts a new segment.
MAX_GAP_SECONDS: Final = 2.0
# Once a segment is this long, the next sentence end closes it.
SENTENCE_SPLIT_AFTER_SECONDS: Final = 10.0
# Vendors can place the last words a little past the end of the audio.
_OVERSHOOT_WARNING_SECONDS: Final = 0.5
_SENTENCE_END: Final = re.compile(
    r"[.?!\u3002\uff1f\uff01\u2026][\"'\u201d\u2019)\]]*$"
)
# A language code with optional subtags, such as en, eng, en-US or zh-Hans.
_LANGUAGE_CODE: Final = re.compile(r"[A-Za-z]{2,8}([-_][A-Za-z0-9]{1,8}){0,3}")


@dataclass(frozen=True, slots=True)
class SpokenWord:
    """A word and the text that separates it from the word before.

    Attributes:
        word (Word): The word with its timing.
        joiner (str): Usually a space; empty for scripts written without spaces.
    """

    word: Word
    joiner: str = " "

    @property
    def text(self) -> str:
        """The word as it should be displayed.

        Returns:
            str: With punctuation when the vendor supplied it.
        """
        return self.word.punctuated_word or self.word.word


@dataclass(frozen=True, slots=True)
class AudioEvent:
    """A sound that is not speech, such as laughter.

    Attributes:
        text (str): Vendor's description, for example ``(laughter)``.
        start (float): Start time in seconds.
        end (float): End time in seconds.
    """

    text: str
    start: float
    end: float


class TranscriptParseError(TranscriptionError):
    """A vendor response that is not a transcript we can read.

    Args:
        vendor (str): Vendor name.
        reason (str): What is wrong, without quoting the response.
    """

    def __init__(self, vendor: str, reason: str) -> None:
        super().__init__(
            f"Could not read the {vendor} response: {reason}",
            service_name=vendor,
            error_code=ErrorCode.TRANSCRIPT_PARSE_ERROR,
        )
        self.vendor: str = vendor
        self.reason: str = reason

    def __reduce__(self) -> str | tuple[object, ...]:
        """Describe how to rebuild the error when it is unpickled.

        The default for exceptions would pass the finished message to a
        constructor that takes the vendor and the reason.

        Returns:
            str | tuple[object, ...]: Class, its arguments and the state.
        """
        return (type(self), (self.vendor, self.reason), self.__dict__)


class WordClock:
    """Turn vendor timestamps into usable ones without dropping any word.

    A missing, negative or backwards time is replaced by its neighbour, and
    times past the end of the audio are pulled back to it.

    Args:
        duration_seconds (float): Audio duration, or 0.0 when unknown.
    """

    def __init__(self, duration_seconds: float) -> None:
        self._duration: float = duration_seconds
        self._previous_end: float = 0.0
        self.repaired: int = 0

    def read(self, start: object, end: object) -> tuple[float, float]:
        """Clean one pair of timestamps.

        Args:
            start (object): Start time as found in the response.
            end (object): End time as found in the response.

        Returns:
            tuple[float, float]: Start and end with ``0 <= start <= end``.
        """
        first = finite_float(start)
        last = finite_float(end)
        if first is None or first < 0:
            first = self._previous_end
            self.repaired += 1
        if last is None or last < first:
            last = first
            self.repaired += 1
        if self._duration > 0 and last > self._duration:
            if last - self._duration > _OVERSHOOT_WARNING_SECONDS:
                self.repaired += 1
            first, last = min(first, self._duration), self._duration
        self._previous_end = last
        return first, last


def load_payload(body: bytes, *, vendor: str) -> dict[str, object]:
    """Decode a response body that must be a JSON object.

    Args:
        body (bytes): Response body.
        vendor (str): Vendor name, used in the error.

    Returns:
        dict[str, object]: The decoded object.

    Raises:
        TranscriptParseError: If the body is not a JSON object.
    """
    try:
        payload = cast("object", json.loads(body))
    except (ValueError, RecursionError):
        raise TranscriptParseError(vendor, "the body is not JSON") from None
    mapping = as_mapping(payload)
    if mapping is None:
        raise TranscriptParseError(vendor, "the body is not a JSON object")
    return mapping


def as_mapping(value: object) -> dict[str, object] | None:
    """Accept a decoded JSON object.

    Args:
        value (object): Decoded JSON value.

    Returns:
        dict[str, object] | None: The object, or None for any other type.
    """
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def as_list(value: object) -> list[object] | None:
    """Accept a decoded JSON array.

    Args:
        value (object): Decoded JSON value.

    Returns:
        list[object] | None: The array, or None for any other type.
    """
    return cast("list[object]", value) if isinstance(value, list) else None


def finite_float(value: object) -> float | None:
    """Accept a finite JSON number.

    Args:
        value (object): Decoded JSON value.

    Returns:
        float | None: The number, or None for anything else.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    # #EDGE: data-integrity: JSON integers have no size limit, and one too large
    # for a float must read as missing, not crash a paid response.
    # #VERIFY: tests/unit/test_asr_hostile_values.py.
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def language_code(value: object) -> str | None:
    """Accept a vendor's language code.

    Args:
        value (object): Decoded JSON value.

    Returns:
        str | None: The code, or None for anything that does not look like one.
    """
    # #EDGE: data-integrity: the language is copied into the output files as it
    # is, unlike transcript text, so a lone surrogate or a control character
    # there would fail a paid response while the files are written.
    # #VERIFY: tests/unit/test_asr_hostile_values.py.
    if not isinstance(value, str) or not _LANGUAGE_CODE.fullmatch(value):
        return None
    return value


def clip_unit(value: float | None) -> float | None:
    """Clip a confidence to the range 0.0 to 1.0.

    Args:
        value (float | None): Vendor confidence, possibly missing.

    Returns:
        float | None: Clipped value; a missing score stays None, never 0.0.
    """
    return None if value is None else min(1.0, max(0.0, value))


def build_utterances(
    words: Sequence[SpokenWord], events: Sequence[AudioEvent] = ()
) -> tuple[Utterance, ...]:
    """Group words into speech segments and order them with the audio events.

    A new segment starts when the speaker changes, after a silence longer than
    ``MAX_GAP_SECONDS``, or after a sentence end once the segment has lasted
    ``SENTENCE_SPLIT_AFTER_SECONDS``. An audio event is its own utterance and
    does not cut a sentence in two.

    Args:
        words (Sequence[SpokenWord]): Words in the vendor's order.
        events (Sequence[AudioEvent]): Non-speech sounds.

    Returns:
        tuple[Utterance, ...]: In order of start time, with identifiers set.
    """
    segments: list[list[SpokenWord]] = []
    segment_end = 0.0
    for spoken in words:
        if segments and not _starts_segment(segments[-1], segment_end, spoken):
            segments[-1].append(spoken)
            segment_end = max(segment_end, spoken.word.end)
        else:
            segments.append([spoken])
            segment_end = spoken.word.end

    pending = [_speech_utterance(segment) for segment in segments]
    pending += [
        Utterance(
            id="",
            start=event.start,
            end=event.end,
            text=event.text,
            kind=UtteranceKind.AUDIO_EVENT,
        )
        for event in events
    ]
    # Stable sort: speech comes before an event that starts at the same moment.
    pending.sort(key=lambda utterance: utterance.start)
    return tuple(
        utterance.model_copy(update={"id": utterance_id(position)})
        for position, utterance in enumerate(pending, start=1)
    )


def _starts_segment(
    segment: list[SpokenWord], segment_end: float, spoken: SpokenWord
) -> bool:
    """Decide whether a word begins a new segment.

    Args:
        segment (list[SpokenWord]): Words of the current segment.
        segment_end (float): Latest end time in the current segment.
        spoken (SpokenWord): The next word.

    Returns:
        bool: True if the word belongs to a new segment.
    """
    previous = segment[-1]
    if spoken.word.speaker != previous.word.speaker:
        return True
    if spoken.word.start - segment_end > MAX_GAP_SECONDS:
        return True
    lasted = previous.word.end - segment[0].word.start
    return (
        lasted >= SENTENCE_SPLIT_AFTER_SECONDS
        and _SENTENCE_END.search(previous.text) is not None
    )


def _speech_utterance(segment: list[SpokenWord]) -> Utterance:
    """Make one utterance from the words of a segment.

    Args:
        segment (list[SpokenWord]): Non-empty, same speaker.

    Returns:
        Utterance: Without its identifier, which depends on the final order.
    """
    first, *rest = segment
    text = first.text + "".join(word.joiner + word.text for word in rest)
    return Utterance(
        id="",
        speaker=first.word.speaker,
        start=first.word.start,
        end=max(spoken.word.end for spoken in segment),
        text=text,
        confidence=_mean(_confidences(spoken.word for spoken in segment)),
        words=tuple(spoken.word for spoken in segment),
    )


def summarize_speakers(utterances: Sequence[Utterance]) -> tuple[Speaker, ...]:
    """Total the speaking time of each known speaker.

    Args:
        utterances (Sequence[Utterance]): Segments of one transcript.

    Returns:
        tuple[Speaker, ...]: Ordered by speaker number. Audio events and words
            without a speaker are not counted.
    """
    totals: dict[str, tuple[float, int]] = {}
    for utterance in utterances:
        if utterance.speaker is None or utterance.kind is not UtteranceKind.SPEECH:
            continue
        duration, count = totals.get(utterance.speaker, (0.0, 0))
        totals[utterance.speaker] = (duration + utterance.duration, count + 1)
    return tuple(
        Speaker(
            id=identifier,
            label=speaker_label(identifier),
            total_duration=totals[identifier][0],
            utterance_count=totals[identifier][1],
        )
        # Shorter identifiers first, so speaker_2 sorts before speaker_10.
        for identifier in sorted(totals, key=lambda item: (len(item), item))
    )


def assemble_result(
    *,
    transcript: str,
    words: Sequence[SpokenWord],
    events: Sequence[AudioEvent],
    provider: str,
    model: str,
    language: str,
    duration_seconds: float,
    summary: str | None = None,
) -> TranscriptionResult:
    """Build the result from what a vendor parser extracted.

    Args:
        transcript (str): The vendor's full text.
        words (Sequence[SpokenWord]): Words in the vendor's order.
        events (Sequence[AudioEvent]): Non-speech sounds.
        provider (str): Vendor name.
        model (str): Model requested.
        language (str): Language of the transcript.
        duration_seconds (float): Vendor's audio duration, or 0.0 if absent.
        summary (str | None): Vendor summary, if one was asked for.

    Returns:
        TranscriptionResult: Cost and processing time are filled in later.
    """
    utterances = build_utterances(words, events)
    # With events but no words, the text only names the sounds.
    if not words and not events and transcript.strip():
        # Keep the text rather than lose it: one block, no speaker, no words.
        logger.warning("asr_transcript_without_words", provider=provider)
        utterances = (
            Utterance(
                id=utterance_id(1),
                start=0.0,
                end=duration_seconds,
                text=transcript.strip(),
            ),
        )
    confidences = _confidences(spoken.word for spoken in words)
    return TranscriptionResult(
        transcript=transcript.strip(),
        utterances=utterances,
        speakers=summarize_speakers(utterances),
        words=tuple(spoken.word for spoken in words),
        summary=summary,
        metadata=TranscriptionMetadata(
            duration_seconds=duration_seconds,
            word_count=len(words),
            confidence_mean=_mean(confidences),
            confidence_min=min(confidences, default=None),
            provider=provider,
            model=model,
            language=language,
        ),
    )


def _confidences(words: Iterable[Word]) -> list[float]:
    """Collect the confidences that were reported.

    Args:
        words (Iterable[Word]): Words to read.

    Returns:
        list[float]: Missing scores are left out.
    """
    return [word.confidence for word in words if word.confidence is not None]


def _mean(values: list[float]) -> float | None:
    """Average confidences.

    Args:
        values (list[float]): Scores between 0.0 and 1.0.

    Returns:
        float | None: Mean, or None when there are no scores.
    """
    # Rounding can push a mean of ones just past 1.0, which the model rejects.
    return clip_unit(math.fsum(values) / len(values)) if values else None
