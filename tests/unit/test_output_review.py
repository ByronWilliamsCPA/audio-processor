"""The review queue: what to listen to first, within a budget."""

from __future__ import annotations

import json
from typing import Any

import pytest
import structlog.testing

from audio_processor.core.models import UtteranceKind
from audio_processor.services import review
from audio_processor.services.transcript_formatter import render_artifacts

from .output_factories import make_context, make_result, make_utterance, meeting

pytestmark = pytest.mark.unit


def review_of(result=None, **context: Any) -> dict[str, Any]:
    artifacts = render_artifacts(result or meeting(), make_context(**context))
    return json.loads(artifacts["review.json"])


def flagged(report: dict[str, Any]) -> list[str]:
    return [w["text"] for window in report["windows"] for w in window["flagged_words"]]


def scattered(count: int = 30):
    """Utterances 10 s apart, each with one word of falling confidence."""
    return make_result(
        *[
            make_utterance(
                n + 1,
                f"a b c d word{n} e f g h",
                n * 10.0,
                n * 10.0 + 4.5,
                confidence=[0.999] * 4 + [0.9 - n / 100] + [0.999] * 4,
            )
            for n in range(count)
        ]
    )


@pytest.mark.parametrize("budget", [0.0, 1.0, 3.5, 12.0, 40.0, 600.0])
def test_the_listening_time_never_exceeds_the_budget(budget):
    report = review_of(
        scattered(), audio_duration_seconds=300.0, review_budget_seconds=budget
    )

    total = sum(w["end_ms"] - w["start_ms"] for w in report["windows"]) / 1000
    assert total <= budget + 0.001
    assert report["covered_seconds"] == pytest.approx(total)
    assert report["covered_percent"] == pytest.approx(total / 3.0, abs=0.01)


def test_the_least_confident_words_are_chosen_first():
    report = review_of(
        scattered(), audio_duration_seconds=300.0, review_budget_seconds=8.0
    )

    assert flagged(report) == ["word28", "word29"]
    assert report["effective_cutoff"] == pytest.approx(0.62)
    assert report["method"] == "low_confidence"
    starts = [w["start_ms"] for w in report["windows"]]
    assert starts == sorted(starts)


def test_a_window_holds_three_words_of_context():
    window = review_of(
        scattered(1), audio_duration_seconds=30.0, review_budget_seconds=60.0
    )["windows"][0]

    assert window["text"] == "b c d word0 e f g"
    assert (window["start_ms"], window["end_ms"]) == (500, 4000)
    assert window["playback_url"] == "#t=0.5,4"
    assert window["speaker_ids"] == ["speaker_0"]
    assert window["flagged_words"][0]["utterance_id"] == "utt-00001"
    assert window["flagged_words"][0]["word_index"] == 4


def test_words_the_vendor_is_sure_of_are_not_listed():
    result = make_result(make_utterance(1, "all very clear", 0, 3, confidence=1.0))

    report = review_of(result)

    assert report["windows"] == []
    assert report["effective_cutoff"] is None


def test_an_unknown_confidence_is_not_treated_as_zero():
    result = make_result(
        make_utterance(1, "no scores here", 0, 3, confidence=None),
    )

    report = review_of(result)

    assert report["windows"] == []
    assert report["words_without_confidence"] == 3
    assert report["words_ranked"] == 0
    assert "no vendor confidence" in report["notes"][0]


def test_context_does_not_stretch_across_a_long_silence():
    result = make_result(
        make_utterance(1, "early words", 0, 2, confidence=1.0),
        make_utterance(2, "doubtful", 80, 81, confidence=0.2),
    )

    window = review_of(result)["windows"][0]

    assert window["start_ms"] == 70_000


def second_vendor():
    changed = meeting(provider="elevenlabs", model="scribe_v2", language="eng")
    swaps = {"4.7%": "7.4%", "Our": "Or"}
    utterances = tuple(
        make_utterance(
            n,
            " ".join(swaps.get(word, word) for word in u.text.split()),
            u.start,
            u.end,
            speaker=u.speaker,
        )
        for n, u in enumerate(changed.utterances, 1)
    )
    return changed.model_copy(update={"utterances": utterances})


def test_a_number_that_differs_comes_before_everything_else():
    report = review_of(secondary_result=second_vendor(), review_budget_seconds=5.0)

    assert report["method"] == "cross_check"
    assert len(report["windows"]) == 1
    window = report["windows"][0]
    assert "number_differs" in window["reasons"]
    assert window["differences"] == [{"primary": "4.7%", "second": "7.4%"}]
    assert report["cross_check"]["listed"] == 1
    assert report["cross_check"]["left_out"] == 1


def test_the_cross_check_changes_the_review_but_never_the_transcript():
    alone = render_artifacts(meeting(), make_context())
    checked = render_artifacts(
        meeting(), make_context(secondary_result=second_vendor())
    )

    assert set(alone) == set(checked)
    for name in set(alone) - {"review.json"}:
        assert alone[name] == checked[name], name
    assert alone["review.json"] != checked["review.json"]
    summary = json.loads(checked["review.json"])["cross_check"]
    assert (summary["provider"], summary["model"]) == ("elevenlabs", "scribe_v2")
    assert summary["agreed_positions"] == summary["compared_positions"] - 2


def test_words_only_the_second_engine_heard_are_listed():
    primary = make_result(
        make_utterance(1, "we will vote", 0, 3, confidence=1.0),
        make_utterance(2, "thank you", 30, 31, confidence=1.0),
    )
    second = make_result(
        make_utterance(1, "we will vote", 0, 3, confidence=1.0),
        make_utterance(2, "all in favour say aye", 12, 14, speaker="speaker_1"),
        make_utterance(3, "thank you", 30, 31, confidence=1.0),
        provider="elevenlabs",
    )

    window = review_of(primary, secondary_result=second)["windows"][0]

    assert window["reasons"] == ["only_in_second"]
    assert window["differences"] == [{"primary": "", "second": "all in favour say aye"}]
    assert window["start_ms"] <= 12_000 <= 14_000 <= window["end_ms"]
    assert window["flagged_words"] == []


def test_a_second_transcript_without_words_is_noted_and_ignored():
    empty = make_result(
        make_utterance(1, "noise", 0, 1, kind=UtteranceKind.AUDIO_EVENT)
    )

    report = review_of(secondary_result=empty)

    assert report["method"] == "low_confidence"
    assert report["cross_check"] is None
    assert "No cross-check" in report["notes"][0]


def test_the_report_makes_no_accuracy_claim():
    report = review_of(secondary_result=second_vendor())

    assert report["status"] == "machine_draft"
    assert "not an error rate" in report["disclaimer"]
    assert "can be wrong" in report["disclaimer"]
    assert "accuracy" not in json.dumps(report).lower()


def test_words_past_the_end_of_the_audio_stay_in_their_window():
    # A vendor's last words can overshoot the audio; they are clamped to its
    # end, where they take no time at all.
    result = make_result(
        make_utterance(
            1,
            "we will now close the meeting at 5 Okonkwo",
            83.0,
            92.0,
            confidence=[0.999] * 8 + [0.2],
        )
    )

    window = review_of(result, audio_duration_seconds=90.0)["windows"][0]

    assert window["text"] == "meeting at 5 Okonkwo"
    assert "contains_number" in window["reasons"]
    assert window["speaker_ids"] == ["speaker_0"]


def test_a_next_word_that_only_starts_at_the_window_end_is_left_out():
    result = make_result(
        make_utterance(
            1, "doubtful b c d e f", 0.0, 6.0, confidence=[0.2] + [0.999] * 5
        )
    )

    window = review_of(result)["windows"][0]

    assert (window["end_ms"], window["text"]) == (4000, "doubtful b c d")


def test_a_lone_stutter_of_one_vendor_is_not_listed():
    primary = make_result(make_utterance(1, "we will we vote", 0, 4, confidence=1.0))
    second = make_result(
        make_utterance(1, "we will we we vote", 0, 4, confidence=1.0),
        provider="elevenlabs",
    )

    report = review_of(primary, secondary_result=second)

    assert report["windows"] == []
    assert report["cross_check"]["agreed_positions"] < 5


def test_a_missing_second_transcript_is_said_in_the_list_and_nowhere_else():
    alone = render_artifacts(meeting(), make_context())
    failed = render_artifacts(
        meeting(), make_context(cross_check_failure="The second vendor refused.")
    )

    for name in set(alone) - {"review.json"}:
        assert alone[name] == failed[name], name
    report = json.loads(failed["review.json"])
    assert report["method"] == "low_confidence"
    assert report["cross_check"] is None
    assert "No cross-check: The second vendor refused." in report["notes"]


def test_a_comparison_that_breaks_costs_the_findings_and_not_the_transcript(
    monkeypatch: pytest.MonkeyPatch,
):
    def broken(*transcripts: object) -> None:
        msg = "what was said at the meeting"
        raise RuntimeError(msg)

    monkeypatch.setattr(review, "compare_transcripts", broken)

    with structlog.testing.capture_logs() as events:
        artifacts = render_artifacts(
            meeting(), make_context(secondary_result=second_vendor())
        )

    report = json.loads(artifacts["review.json"])
    assert report["cross_check"] is None
    assert any("could not be compared" in note for note in report["notes"])
    assert artifacts["transcript.txt"]
    assert [event["event"] for event in events] == ["cross_check_comparison_failed"]
    assert "what was said" not in f"{events} {report}"
