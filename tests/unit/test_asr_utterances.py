"""Tests for building utterances from words."""

from __future__ import annotations

from audio_processor.asr.utterances import (
    AudioEvent,
    SpokenWord,
    WordClock,
    assemble_result,
    build_utterances,
)
from audio_processor.core.models import UtteranceKind, Word


def spoken(text, start, end, speaker="speaker_0", confidence=1.0, joiner=" "):
    word = Word(word=text, start=start, end=end, speaker=speaker, confidence=confidence)
    return SpokenWord(word, joiner)


def texts(utterances):
    return [utterance.text for utterance in utterances]


def test_new_utterance_when_the_speaker_changes():
    words = [
        spoken("yes", 0, 1),
        spoken("no", 1, 2, speaker="speaker_1"),
        spoken("maybe", 2, 3, speaker=None),
        spoken("so", 3, 4, speaker=None),
    ]

    result = build_utterances(words)

    assert texts(result) == ["yes", "no", "maybe so"]
    assert [u.speaker for u in result] == ["speaker_0", "speaker_1", None]
    assert [u.id for u in result] == ["utt-00001", "utt-00002", "utt-00003"]


def test_gap_must_exceed_two_seconds():
    words = [spoken("a", 0, 1), spoken("b", 3.0, 4), spoken("c", 6.01, 7)]

    assert texts(build_utterances(words)) == ["a b", "c"]


def test_the_gap_is_measured_from_the_latest_end():
    # A short word inside a long one must not open a gap after itself.
    words = [spoken("long", 0, 10), spoken("in", 1, 2), spoken("next", 11, 12)]

    assert texts(build_utterances(words)) == ["long in next"]


def test_sentence_end_splits_only_after_ten_seconds():
    words = [
        spoken("Short.", 0, 1),
        spoken("Still", 1.5, 3),
        spoken("going", 3, 4.5),
        spoken("on", 4.5, 6),
        spoken("and", 6, 8),
        spoken("done.", 8, 10.0),
        spoken("Next", 10.2, 11),
    ]

    assert texts(build_utterances(words)) == [
        "Short. Still going on and done.",
        "Next",
    ]


def test_no_split_without_a_sentence_end():
    words = [spoken("um", i, i + 1) for i in range(30)]

    assert len(build_utterances(words)) == 1


def test_sentence_end_may_be_followed_by_a_quote():
    words = [spoken('"Stop."', 0, 10.5), spoken("Then", 10.6, 11)]

    assert texts(build_utterances(words)) == ['"Stop."', "Then"]


def test_an_event_is_its_own_utterance_and_keeps_the_sentence_whole():
    words = [spoken("I", 0, 0.5), spoken("agree", 1.5, 2)]
    events = [AudioEvent("(laughter)", 0.6, 1.4)]

    result = build_utterances(words, events)

    assert texts(result) == ["I agree", "(laughter)"]
    assert result[1].kind is UtteranceKind.AUDIO_EVENT
    assert result[1].speaker is None
    assert result[1].confidence is None


def test_events_are_ordered_by_start_time():
    words = [spoken("after", 5, 6)]
    events = [AudioEvent("(music)", 0, 4)]

    result = build_utterances(words, events)

    assert [(u.id, u.text) for u in result] == [
        ("utt-00001", "(music)"),
        ("utt-00002", "after"),
    ]


def test_confidence_is_the_mean_of_reported_scores():
    words = [
        spoken("a", 0, 1, confidence=0.5),
        spoken("b", 1, 2, confidence=None),
        spoken("c", 2, 3, confidence=1.0),
    ]

    assert build_utterances(words)[0].confidence == 0.75
    assert build_utterances([words[1]])[0].confidence is None


def test_words_are_joined_as_the_vendor_spaced_them():
    words = [spoken("\u4f1a", 0, 1), spoken("\u8b70", 1, 2, joiner="")]

    assert build_utterances(words)[0].text == "\u4f1a\u8b70"


def test_speaker_totals_skip_events_and_unknown_speakers():
    result = assemble_result(
        transcript="a b c",
        words=[
            spoken("a", 0, 1, speaker="speaker_10"),
            spoken("b", 2, 5, speaker="speaker_2"),
            spoken("c", 5, 6, speaker=None),
        ],
        events=[AudioEvent("(cough)", 6, 7)],
        provider="deepgram",
        model="nova-3",
        language="en",
        duration_seconds=10.0,
    )

    assert [(s.id, s.label, s.total_duration) for s in result.speakers] == [
        ("speaker_2", "Speaker 3", 3.0),
        ("speaker_10", "Speaker 11", 1.0),
    ]
    assert result.metadata.word_count == 3


def test_ten_perfect_scores_do_not_exceed_one():
    words = [spoken("a", i, i + 1, confidence=1.0) for i in range(10)]

    result = assemble_result(
        transcript="a",
        words=words,
        events=[],
        provider="deepgram",
        model="nova-3",
        language="en",
        duration_seconds=10.0,
    )

    assert result.metadata.confidence_mean == 1.0
    assert result.metadata.confidence_min == 1.0


def test_text_without_words_is_kept_as_one_block():
    result = assemble_result(
        transcript=" Hello there. ",
        words=[],
        events=[],
        provider="deepgram",
        model="nova-3",
        language="en",
        duration_seconds=3.0,
    )

    assert [(u.text, u.start, u.end, u.speaker) for u in result.utterances] == [
        ("Hello there.", 0.0, 3.0, None)
    ]
    assert result.metadata.confidence_mean is None


def test_clock_repairs_bad_times_without_dropping_words():
    clock = WordClock(10.0)

    assert clock.read(1.0, 2.0) == (1.0, 2.0)
    assert clock.read(None, None) == (2.0, 2.0)
    assert clock.read(-1.0, 3.0) == (2.0, 3.0)
    assert clock.read(5.0, 4.0) == (5.0, 5.0)
    assert clock.read(float("nan"), 6.0) == (5.0, 6.0)
    not_numbers = {"start": True, "end": "7"}
    assert clock.read(**not_numbers) == (6.0, 6.0)
    assert clock.read(9.5, 12.0) == (9.5, 10.0)
    assert clock.read(11.0, 11.5) == (10.0, 10.0)


def test_clock_without_a_duration_does_not_clamp():
    assert WordClock(0.0).read(100.0, 101.0) == (100.0, 101.0)
