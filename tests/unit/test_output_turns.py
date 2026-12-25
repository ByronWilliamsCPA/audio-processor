"""Turn merging, cleaning and time blocks shared by every output."""

from __future__ import annotations

import pytest

from audio_processor.core.exceptions import AudioProcessorError, ErrorCode
from audio_processor.core.models import UtteranceKind
from audio_processor.services.turns import (
    clean_text,
    format_clock,
    merge_turns,
    prepared_result,
    seconds_to_ms,
    speaker_labels,
    speech_words,
    time_blocks,
    utterance_pieces,
)

from .output_factories import make_result, make_utterance

pytestmark = pytest.mark.unit


def test_same_speaker_close_in_time_is_one_turn():
    turns = merge_turns(
        [make_utterance(1, "one two", 0, 2), make_utterance(2, "three", 4.9, 6)]
    )

    assert [t.text for t in turns] == ["one two three"]
    assert (turns[0].start, turns[0].end) == (0, 6)


@pytest.mark.parametrize(
    ("second", "why"),
    [
        (make_utterance(2, "three", 5.1, 6), "silence longer than the gap"),
        (make_utterance(2, "three", 2.5, 6, speaker="speaker_1"), "other speaker"),
        (make_utterance(2, "three", 2.5, 61), "turn would be longer than 60 s"),
        (make_utterance(2, "three", 2.5, 6, speaker=None), "unknown speaker"),
    ],
)
def test_a_new_turn_starts(second, why):
    turns = merge_turns([make_utterance(1, "one two", 0, 2), second])

    assert len(turns) == 2, why


def test_unknown_speakers_are_never_merged_together():
    turns = merge_turns(
        [
            make_utterance(1, "one", 0, 1, speaker=None),
            make_utterance(2, "two", 1, 2, speaker=None),
        ]
    )

    assert len(turns) == 2


def test_a_sound_is_its_own_turn_and_ends_the_one_before():
    turns = merge_turns(
        [
            make_utterance(1, "one", 0, 1),
            make_utterance(2, "laughs", 1, 2, kind=UtteranceKind.AUDIO_EVENT),
            make_utterance(3, "two", 2, 3),
        ]
    )

    assert [t.text for t in turns] == ["one", "[laughs]", "two"]


def test_turn_confidence_is_weighted_by_duration():
    turns = merge_turns(
        [
            make_utterance(1, "long", 0, 3, confidence=0.9),
            make_utterance(2, "short", 3, 4, confidence=0.5),
        ]
    )

    assert turns[0].confidence == pytest.approx(0.8)


def test_turn_confidence_is_unknown_when_the_vendor_gave_none():
    turns = merge_turns([make_utterance(1, "hello there", 0, 1, confidence=None)])

    assert turns[0].confidence is None


def test_blocks_are_titled_by_their_ten_minutes():
    turns = merge_turns(
        [make_utterance(1, "a", 5, 6), make_utterance(2, "b", 1205, 1206)]
    )

    assert [b.title for b in time_blocks(turns)] == [
        "00:00:00 to 00:10:00",
        "00:20:00 to 00:30:00",
    ]


def test_clock_passes_one_hour():
    assert format_clock(3723.9) == "01:02:03"


def test_control_characters_and_newlines_are_removed():
    assert clean_text("a\x00b\n\nWEBVTT\tc\ud800 ") == "ab WEBVTT c"


def test_cleaning_drops_blank_utterances_orders_and_clamps():
    result = make_result(
        make_utterance(2, "later words", 8, 12.5),
        make_utterance(1, "first words", 1, 2),
        make_utterance(3, "\x01", 3, 4),
    )

    prepared = prepared_result(result, 10.0)

    assert [u.id for u in prepared.utterances] == ["utt-00001", "utt-00002"]
    assert prepared.utterances[-1].end == 10.0
    assert max(w.end for w in prepared.utterances[-1].words) == 10.0
    assert result.utterances[0].end == 12.5, "the input is not changed"


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_time_that_is_not_a_number_is_a_parse_error(bad):
    result = make_result(make_utterance(1, "word", 0, 1)).model_copy(
        update={
            "utterances": (
                make_utterance(1, "word", 0, 1).model_copy(update={"end": bad}),
            )
        }
    )

    with pytest.raises(AudioProcessorError) as error:
        prepared_result(result, 10.0)

    assert error.value.error_code == ErrorCode.TRANSCRIPT_PARSE_ERROR


def test_labels_without_diarisation_name_nobody():
    result = make_result(make_utterance(1, "hello", 0, 1, speaker=None))

    assert speaker_labels(result).for_speaker(None) is None


def test_an_unknown_speaker_in_a_labelled_transcript_is_called_unknown():
    result = make_result(
        make_utterance(1, "hello", 0, 1),
        make_utterance(2, "who", 2, 3, speaker=None),
    )

    labels = speaker_labels(result)

    assert labels.for_speaker(None) == "Unknown speaker"
    assert labels.for_speaker("speaker_0") == "Speaker 1"


def test_pieces_fall_back_to_shares_of_the_time_without_word_timings():
    utterance = make_utterance(1, "ab abcd", 0, 6).model_copy(update={"words": ()})

    short, long = utterance_pieces(utterance)

    assert (short.text, long.text) == ("ab", "abcd")
    assert (short.start, long.end) == (0, 6)
    assert short.end == long.start
    assert long.end - long.start > short.end - short.start
    assert short.word_index is None


def test_speech_words_skip_sounds():
    result = make_result(
        make_utterance(1, "one", 0, 1),
        make_utterance(2, "laughs", 1, 2, kind=UtteranceKind.AUDIO_EVENT),
    )

    assert [w.text for w in speech_words(result)] == ["one"]


@pytest.mark.parametrize(("seconds", "milliseconds"), [(1.001, 1001), (4.35, 4350)])
def test_milliseconds_are_rounded_not_cut_off(seconds, milliseconds):
    assert seconds_to_ms(seconds) == milliseconds
