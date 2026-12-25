"""Choose what a person should listen to first.

The queue is sized by a listening budget, not by a confidence cutoff, because
vendor confidence scales differ and none is calibrated. Words are ranked by the
vendor's own confidence, lowest first, each widened by a little context, and
taken until the budget is used. With a second transcript, the places where the
two differ come first.

Nothing here is an error rate or a quality score, and the primary transcript is
never edited.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict

from audio_processor.services.crosscheck import (
    Difference,
    compare_transcripts,
    is_capitalised,
)
from audio_processor.services.turns import (
    playback_fragment,
    prepared_result,
    seconds_to_ms,
    speech_words,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from audio_processor.core.models import ArtifactContext, TranscriptionResult
    from audio_processor.services.crosscheck import CrossCheck
    from audio_processor.services.turns import SpokenWord

CONTEXT_WORDS: Final = 3
# Context never reaches further than this, so that a word beside a long silence
# does not turn minutes of nothing into listening time.
CONTEXT_SECONDS: Final = 10.0
MERGE_GAP_SECONDS: Final = 2.0
# #ASSUME: data integrity: a word the vendor scores this high is not worth a
# listener's time. It only matters for short recordings, where the budget would
# otherwise list every word. Nobody has validated the value.
# #VERIFY: compare against a human-checked transcript once one exists.
NEVER_LIST_AT_CONFIDENCE: Final = 0.99
# Longest run of one-sided words listed as one item.
_MAX_RUN_WORDS: Final = 20
_EPSILON: Final = 1e-6
_RISK_CHARACTERS: Final = re.compile(r"[\d$%]")

DISCLAIMER: Final = (
    "This list shows where to listen first. It is not an error rate, and text "
    "outside it has not been checked. Confidence values are the vendor's own and "
    "are not calibrated."
)
CROSS_CHECK_DISCLAIMER: Final = (
    "A difference between two vendors does not say which one is right, and both "
    "can be wrong in the same place."
)

Reason = Literal[
    "number_differs",
    "name_differs",
    "wording_differs",
    "only_in_primary",
    "only_in_second",
    "low_confidence",
    "contains_number",
    "contains_name",
]
_REASON_ORDER: Final[tuple[Reason, ...]] = (
    "number_differs",
    "name_differs",
    "only_in_primary",
    "only_in_second",
    "wording_differs",
    "low_confidence",
    "contains_number",
    "contains_name",
)


class _Model(BaseModel):
    """Base of the review.json models."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class FlaggedWord(_Model):
    """A word that put a passage on the list.

    Attributes:
        text (str): The word as written.
        start_ms (int): Start in milliseconds.
        end_ms (int): End in milliseconds.
        confidence (float | None): Vendor confidence, if reported.
        utterance_id (str): Utterance holding the word.
        word_index (int | None): Position in that utterance's words.
    """

    text: str
    start_ms: int
    end_ms: int
    confidence: float | None
    utterance_id: str
    word_index: int | None


class TextDifference(_Model):
    """Both readings of one disagreement.

    Attributes:
        primary (str): The transcript's words, empty when it has none.
        second (str): The second vendor's words, empty when it has none.
    """

    primary: str
    second: str


class ReviewWindow(_Model):
    """One passage to listen to.

    Attributes:
        start_ms (int): Start in milliseconds.
        end_ms (int): End in milliseconds.
        playback_url (str): Relative media fragment.
        speaker_ids (tuple[str, ...]): Known speakers heard in the passage.
        reasons (tuple[Reason, ...]): Why it is listed.
        text (str): The transcript's words in the passage.
        flagged_words (tuple[FlaggedWord, ...]): Words that caused the listing.
        differences (tuple[TextDifference, ...]): Disagreements with the second
            vendor inside the passage.
    """

    start_ms: int
    end_ms: int
    playback_url: str
    speaker_ids: tuple[str, ...]
    reasons: tuple[Reason, ...]
    text: str
    flagged_words: tuple[FlaggedWord, ...]
    differences: tuple[TextDifference, ...] = ()


class CrossCheckSummary(_Model):
    """How the second transcript compared.

    Attributes:
        provider (str): Second vendor.
        model (str): Its model.
        compared_positions (int): Aligned word positions.
        agreed_positions (int): Positions with the same normalised words.
        listed (int): Disagreements inside the listed passages.
        left_out (int): Disagreements worth listing that the budget excluded.
    """

    provider: str
    model: str
    compared_positions: int
    agreed_positions: int
    listed: int
    left_out: int


class ReviewReport(_Model):
    """The content of review.json.

    Attributes:
        status (Literal["machine_draft"]): The review status.
        method (Literal["low_confidence", "cross_check"]): How passages were
            chosen.
        disclaimer (str): What the list does not mean.
        provider (str): Vendor of the transcript.
        model (str): Its model.
        budget_seconds (float): Listening time aimed at.
        covered_seconds (float): Listening time listed.
        covered_percent (float): That time as a share of the recording.
        effective_cutoff (float | None): Highest confidence listed for being
            low, or None when no word was listed for it.
        words_ranked (int): Words with a confidence to rank.
        words_without_confidence (int): Words that could not be ranked.
        windows (tuple[ReviewWindow, ...]): Passages in time order.
        cross_check (CrossCheckSummary | None): Present with a second vendor.
        notes (tuple[str, ...]): Anything that limited the list.
    """

    status: Literal["machine_draft"] = "machine_draft"
    method: Literal["low_confidence", "cross_check"]
    disclaimer: str
    provider: str
    model: str
    budget_seconds: float
    covered_seconds: float
    covered_percent: float
    effective_cutoff: float | None
    words_ranked: int
    words_without_confidence: int
    windows: tuple[ReviewWindow, ...]
    cross_check: CrossCheckSummary | None = None
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Candidate:
    """Something that may go on the list, with the time it would take.

    Attributes:
        start (float): Start including context.
        end (float): End including context.
        words (tuple[int, ...]): Indices of the flagged words.
        reason (Reason): Why.
        difference (tuple[TextDifference, ...]): Both readings, if disputed.
    """

    start: float
    end: float
    words: tuple[int, ...]
    reason: Reason
    difference: tuple[TextDifference, ...] = ()


def _with_context(
    words: Sequence[SpokenWord], first: int, last: int, start: float, end: float
) -> tuple[float, float]:
    """Widen a time span by the neighbouring words.

    Args:
        words (Sequence[SpokenWord]): All words in time order.
        first (int): First word of the span.
        last (int): Last word of the span.
        start (float): Start of the span itself.
        end (float): End of the span itself.

    Returns:
        tuple[float, float]: The widened start and end.
    """
    if not words:
        return start, end
    before = words[max(0, first - CONTEXT_WORDS)].start
    after = words[min(len(words) - 1, last + CONTEXT_WORDS)].end
    return (
        min(start, max(before, start - CONTEXT_SECONDS)),
        max(end, min(after, end + CONTEXT_SECONDS)),
    )


def _word_candidate(
    words: Sequence[SpokenWord],
    indices: tuple[int, ...],
    reason: Reason,
    difference: tuple[TextDifference, ...] = (),
) -> _Candidate:
    """Make a candidate from words of the transcript.

    Args:
        words (Sequence[SpokenWord]): All words in time order.
        indices (tuple[int, ...]): Flagged words, ascending.
        reason (Reason): Why.
        difference (tuple[TextDifference, ...]): Both readings, if disputed.

    Returns:
        _Candidate: The candidate with its context.
    """
    start = min(words[i].start for i in indices)
    end = max(words[i].end for i in indices)
    start, end = _with_context(words, indices[0], indices[-1], start, end)
    return _Candidate(start, end, indices, reason, difference)


def _low_confidence(words: Sequence[SpokenWord]) -> list[_Candidate]:
    """Rank words by confidence, lowest first; ties go by time.

    A word without a confidence is unknown, not bad, and is not ranked.

    Args:
        words (Sequence[SpokenWord]): All words in time order.

    Returns:
        list[_Candidate]: One candidate per rankable word.
    """
    ranked = sorted(
        (word.confidence, index)
        for index, word in enumerate(words)
        if word.confidence is not None and word.confidence < NEVER_LIST_AT_CONFIDENCE
    )
    return [_word_candidate(words, (index,), "low_confidence") for _, index in ranked]


def _runs(differences: Sequence[Difference]) -> list[list[Difference]]:
    """Join neighbouring words that only one side has.

    Args:
        differences (Sequence[Difference]): Disagreements in order.

    Returns:
        list[list[Difference]]: Runs of one-sided words, and every paired
        disagreement on its own.
    """
    runs: list[list[Difference]] = []
    for difference in differences:
        previous = runs[-1] if runs else None
        if (
            previous is not None
            and difference.side != "both"
            and previous[-1].side == difference.side
            and previous[-1].position + 1 == difference.position
            and len(previous) < _MAX_RUN_WORDS
        ):
            previous.append(difference)
        else:
            runs.append([difference])
    return runs


def _tier(run: Sequence[Difference]) -> int | None:
    """Priority of a disagreement: lower goes first.

    Args:
        run (Sequence[Difference]): One disagreement or a one-sided run.

    Returns:
        int | None: 0 for numbers and names, 1 for runs of missing words, 2 for
        other wording, or None for a lone stutter, which is not listed.
    """
    if any(d.kind in {"number", "proper_name"} for d in run):
        return 0
    if any(_RISK_CHARACTERS.search(d.primary_text + d.secondary_text) for d in run):
        return 0
    if len(run) > 1:
        return 1
    return None if run[0].repeat else 2


def _difference_reason(run: Sequence[Difference]) -> Reason:
    """Name the kind of a disagreement.

    Args:
        run (Sequence[Difference]): One disagreement or a one-sided run.

    Returns:
        Reason: The reason shown to the reviewer.
    """
    if any(d.kind == "number" for d in run):
        return "number_differs"
    if any(d.kind == "proper_name" for d in run):
        return "name_differs"
    if run[0].side == "primary":
        return "only_in_primary"
    if run[0].side == "secondary":
        return "only_in_second"
    return "wording_differs"


def _difference_candidates(
    words: Sequence[SpokenWord], check: CrossCheck
) -> list[_Candidate]:
    """Order the disagreements by how much they are likely to matter.

    Args:
        words (Sequence[SpokenWord]): All words of the transcript in time order.
        check (CrossCheck): The comparison.

    Returns:
        list[_Candidate]: Numbers and names, then missing runs, then wording;
        within a tier the least confident first.
    """
    starts = [w.start for w in words]
    ordered: list[tuple[int, float, float, _Candidate]] = []
    for run in _runs(check.differences):
        tier = _tier(run)
        if tier is None:
            continue
        pair = (
            TextDifference(
                primary=" ".join(d.primary_text for d in run if d.primary_text),
                second=" ".join(d.secondary_text for d in run if d.secondary_text),
            ),
        )
        reason = _difference_reason(run)
        indices = tuple(sorted({i for d in run for i in d.primary_words}))
        start = min(d.start for d in run)
        if indices:
            candidate = _word_candidate(words, indices, reason, pair)
        else:
            end = max(d.end for d in run)
            at = bisect_left(starts, start)
            span = _with_context(words, at, at - 1, start, end)
            candidate = _Candidate(*span, (), reason, pair)
        confidence = min(
            (d.confidence for d in run if d.confidence is not None), default=1.0
        )
        ordered.append((tier, confidence, start, candidate))
    ordered.sort(key=lambda item: item[:3])
    return [candidate for *_, candidate in ordered]


def _merge(spans: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """Join spans that overlap or are close together.

    Args:
        spans (Sequence[tuple[float, float]]): Time spans in any order.

    Returns:
        list[tuple[float, float]]: Disjoint spans in time order.
    """
    merged: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if merged and start - merged[-1][1] <= MERGE_GAP_SECONDS + _EPSILON:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _covered(candidates: Sequence[_Candidate]) -> float:
    """Listening time of a set of candidates.

    Args:
        candidates (Sequence[_Candidate]): Candidates.

    Returns:
        float: Seconds after merging.
    """
    return sum(
        end - start for start, end in _merge([(c.start, c.end) for c in candidates])
    )


def _within_budget(candidates: Sequence[_Candidate], budget: float) -> int:
    """Count how many candidates, taken in order, fit the budget.

    Adding a candidate never shortens the listening time, so the longest prefix
    that fits can be found by bisection.

    Args:
        candidates (Sequence[_Candidate]): In priority order.
        budget (float): Seconds available.

    Returns:
        int: Length of the longest prefix within the budget.
    """
    low, high = 0, len(candidates)
    while low < high:
        middle = (low + high + 1) // 2
        if _covered(candidates[:middle]) <= budget + _EPSILON:
            low = middle
        else:
            high = middle - 1
    return low


def _window(
    words: Sequence[SpokenWord],
    starts: Sequence[float],
    start: float,
    end: float,
    members: Sequence[_Candidate],
) -> ReviewWindow:
    """Describe one merged passage.

    Args:
        words (Sequence[SpokenWord]): All words in time order.
        starts (Sequence[float]): Their start times.
        start (float): Start of the passage.
        end (float): End of the passage.
        members (Sequence[_Candidate]): Candidates inside it.

    Returns:
        ReviewWindow: The passage.
    """
    # A word clamped to the end of the audio starts and ends on the window's
    # edge. It is inside; the next word, which only starts there, is not.
    inside = [
        i
        for i in range(
            bisect_left(starts, start - _EPSILON),
            bisect_right(starts, end + _EPSILON),
        )
        if starts[i] < end - _EPSILON or words[i].end <= end + _EPSILON
    ]
    flagged = sorted({i for c in members for i in c.words})
    reasons: set[Reason] = {c.reason for c in members}
    if any(_RISK_CHARACTERS.search(words[i].text) for i in inside):
        reasons.add("contains_number")
    if any(is_capitalised(words, i) for i in inside):
        reasons.add("contains_name")
    return ReviewWindow(
        start_ms=seconds_to_ms(start),
        end_ms=seconds_to_ms(end),
        playback_url=playback_fragment(start, end),
        speaker_ids=tuple(
            dict.fromkeys(
                speaker for i in inside if (speaker := words[i].speaker) is not None
            )
        ),
        reasons=tuple(r for r in _REASON_ORDER if r in reasons),
        text=" ".join(words[i].text for i in inside),
        flagged_words=tuple(
            FlaggedWord(
                text=words[i].text,
                start_ms=seconds_to_ms(words[i].start),
                end_ms=seconds_to_ms(words[i].end),
                confidence=words[i].confidence,
                utterance_id=words[i].utterance_id,
                word_index=words[i].word_index,
            )
            for i in flagged
        ),
        differences=tuple(d for c in members for d in c.difference),
    )


def _windows(
    words: Sequence[SpokenWord], chosen: Sequence[_Candidate]
) -> tuple[ReviewWindow, ...]:
    """Merge the chosen candidates into passages.

    Args:
        words (Sequence[SpokenWord]): All words in time order.
        chosen (Sequence[_Candidate]): Candidates within the budget.

    Returns:
        tuple[ReviewWindow, ...]: Passages in time order.
    """
    starts = [w.start for w in words]
    by_time = sorted(chosen, key=lambda c: (c.start, c.end))
    windows: list[ReviewWindow] = []
    taken = 0
    for start, end in _merge([(c.start, c.end) for c in chosen]):
        first = taken
        while taken < len(by_time) and by_time[taken].start <= end:
            taken += 1
        windows.append(_window(words, starts, start, end, by_time[first:taken]))
    return tuple(windows)


def _second_opinion(
    result: TranscriptionResult, context: ArtifactContext
) -> tuple[TranscriptionResult | None, list[str]]:
    """Prepare the second transcript, if there is a usable one.

    Args:
        result (TranscriptionResult): The transcript being reviewed.
        context (ArtifactContext): Job facts.

    Returns:
        tuple[TranscriptionResult | None, list[str]]: The cleaned second
        transcript and any note about why it was not used.
    """
    if context.secondary_result is None:
        failure = context.cross_check_failure
        return None, [f"No cross-check: {failure}"] if failure else []
    second = prepared_result(context.secondary_result, context.audio_duration_seconds)
    if not speech_words(second) or not speech_words(result):
        note = "No cross-check: one of the two transcripts has no words to compare."
        return None, [note]
    return second, []


def build_review(result: TranscriptionResult, context: ArtifactContext) -> ReviewReport:
    """Choose the passages to check within the listening budget.

    Args:
        result (TranscriptionResult): The transcript, already prepared.
        context (ArtifactContext): Budget, duration and any second transcript.

    Returns:
        ReviewReport: The content of review.json.
    """
    words = speech_words(result)
    second, notes = _second_opinion(result, context)
    candidates = _low_confidence(words)
    check = None
    disputed: list[_Candidate] = []
    if second is not None:
        check = compare_transcripts(result, second)
        disputed = _difference_candidates(words, check)
        candidates = disputed + candidates
    chosen = candidates[: _within_budget(candidates, context.review_budget_seconds)]
    windows = _windows(words, chosen)

    unranked = sum(1 for w in words if w.confidence is None)
    if unranked:
        notes.append(f"{unranked} words have no vendor confidence and are not ranked.")
    covered = sum((w.end_ms - w.start_ms) / 1000 for w in windows)
    duration = context.audio_duration_seconds
    cutoffs = [
        words[c.words[0]].confidence for c in chosen if c.reason == "low_confidence"
    ]
    summary = None
    disclaimer = DISCLAIMER
    if second is not None and check is not None:
        listed = min(len(chosen), len(disputed))
        summary = CrossCheckSummary(
            provider=second.metadata.provider,
            model=second.metadata.model,
            compared_positions=check.positions,
            agreed_positions=check.agreed,
            listed=listed,
            left_out=len(disputed) - listed,
        )
        disclaimer = f"{DISCLAIMER} {CROSS_CHECK_DISCLAIMER}"
    return ReviewReport(
        method="low_confidence" if second is None else "cross_check",
        disclaimer=disclaimer,
        provider=result.metadata.provider,
        model=result.metadata.model,
        budget_seconds=context.review_budget_seconds,
        covered_seconds=round(covered, 3),
        covered_percent=round(100 * covered / duration, 2) if duration > 0 else 0.0,
        effective_cutoff=cutoffs[-1] if cutoffs else None,
        words_ranked=len(words) - unranked,
        words_without_confidence=unranked,
        windows=windows,
        cross_check=summary,
        notes=tuple(notes),
    )
